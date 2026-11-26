"""Observaciones inmutables, caché HTTP y presupuesto sin dependencia de RPC."""

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import closing
from pathlib import Path


class NewsStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS observations (
                    id TEXT PRIMARY KEY, observed_at REAL NOT NULL,
                    mint TEXT, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (day TEXT PRIMARY KEY, count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS cache (url TEXT PRIMARY KEY, etag TEXT, modified TEXT);
                CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY, last_attempt REAL,
                    last_success REAL, status TEXT);
                CREATE TABLE IF NOT EXISTS markets (mint TEXT, observed_at REAL, payload TEXT,
                    PRIMARY KEY(mint,observed_at));
                CREATE TABLE IF NOT EXISTS responses (sha256 TEXT PRIMARY KEY, url TEXT,
                    observed_at REAL, body_zlib BLOB);
                CREATE TABLE IF NOT EXISTS retry_schedule (
                    url TEXT PRIMARY KEY, failures INTEGER NOT NULL, retry_at REAL NOT NULL);
            """)

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=10))

    def charge(self, cfg):
        from ..rpc.credits import BudgetExceeded

        day = time.strftime("%Y-%m-%d", time.gmtime())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            daily = db.execute("SELECT count FROM requests WHERE day=?", (day,)).fetchone()
            monthly = db.execute(
                "SELECT coalesce(sum(count),0) FROM requests WHERE day LIKE ?", (day[:7] + "%",)
            ).fetchone()[0]
            if (
                daily and daily[0] >= cfg.daily_request_limit
            ) or monthly >= cfg.monthly_request_limit:
                raise BudgetExceeded("cuota local de noticias agotada")
            db.execute(
                "INSERT INTO requests VALUES (?,1) ON CONFLICT(day) DO UPDATE SET count=count+1",
                (day,),
            )
            db.commit()

    def ready(self, url, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            row = db.execute("SELECT retry_at FROM retry_schedule WHERE url=?", (url,)).fetchone()
        return not row or now >= row[0]

    def defer(self, url, minimum=300, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            row = db.execute("SELECT failures FROM retry_schedule WHERE url=?", (url,)).fetchone()
            failures = (row[0] if row else 0) + 1
            delay = max(minimum, min(21600, 300 * 2 ** min(failures - 1, 7)))
            db.execute(
                "INSERT OR REPLACE INTO retry_schedule VALUES (?,?,?)", (url, failures, now + delay)
            )
            db.commit()

    def clear_retry(self, url):
        with self.connect() as db:
            db.execute("DELETE FROM retry_schedule WHERE url=?", (url,))
            db.commit()

    def save_response(self, url, observed, body):
        digest = hashlib.sha256(url.encode() + b"\0" + body).hexdigest()
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO responses VALUES (?,?,?,?)",
                (digest, url, observed, zlib.compress(body)),
            )
            db.commit()

    def save(self, event):
        stable = {k: v for k, v in event.items() if k != "observed_at"}
        key = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO observations VALUES (?,?,?,?)",
                (key, event["observed_at"], event.get("mint"), json.dumps(event)),
            )
            db.commit()
            return cursor.rowcount

    def events(self):
        with self.connect() as db:
            return [
                json.loads(r[0])
                for r in db.execute("SELECT payload FROM observations ORDER BY observed_at,id")
            ]

    def headers(self, url):
        with self.connect() as db:
            row = db.execute("SELECT etag,modified FROM cache WHERE url=?", (url,)).fetchone()
        return {
            k: v
            for k, v in zip(
                ("If-None-Match", "If-Modified-Since"), row or (None, None), strict=True
            )
            if v
        }

    def cache(self, url, headers):
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO cache VALUES (?,?,?)",
                (url, headers.get("etag"), headers.get("last-modified")),
            )
            db.commit()

    def source_status(self, name, status):
        now = time.time()
        with self.connect() as db:
            db.execute(
                """INSERT INTO sources VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET
                       last_attempt=excluded.last_attempt,status=excluded.status,
                       last_success=coalesce(excluded.last_success,last_success)""",
                (name, now, now if status in {"ok", "not_modified"} else None, status),
            )
            db.commit()

    def market_candidates(self, limit):
        with self.connect() as db:
            return [
                r[0]
                for r in db.execute(
                    """SELECT o.mint FROM observations o
                LEFT JOIN markets m ON o.mint=m.mint WHERE o.mint IS NOT NULL AND o.observed_at>?
                GROUP BY o.mint ORDER BY coalesce(max(m.observed_at),0),max(o.observed_at) DESC
                LIMIT ?""",
                    (time.time() - 86400, limit),
                )
            ]

    def save_market(self, mint, observed, pairs):
        with self.connect() as db:
            db.execute("INSERT INTO markets VALUES (?,?,?)", (mint, observed, json.dumps(pairs)))
            db.commit()

    def status(self):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            sources = [dict(r) for r in db.execute("SELECT * FROM sources")]
            count = db.execute("SELECT count(*) FROM observations").fetchone()[0]
            linked = db.execute(
                "SELECT count(*) FROM observations WHERE mint IS NOT NULL"
            ).fetchone()[0]
            markets = db.execute("SELECT count(*) FROM markets").fetchone()[0]
            requests = dict(db.execute("SELECT day,count FROM requests ORDER BY day"))
        return {
            "mode": "observation_only",
            "observations": count,
            "with_contract": linked,
            "market_snapshots": markets,
            "requests": requests,
            "sources": sources,
        }
