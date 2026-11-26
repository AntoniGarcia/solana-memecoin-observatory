"""Datos crudos, cursores y cohortes durables. Las llamadas async usan to_thread."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .decode import valid_address


class ResearchStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS wallets (
                    address TEXT PRIMARY KEY, source TEXT NOT NULL,
                    enrolled_at REAL NOT NULL, history_start REAL NOT NULL,
                    state TEXT NOT NULL DEFAULT '{}', last_polled REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS transactions (
                    wallet TEXT, signature TEXT, slot INTEGER, block_time REAL,
                    discovered_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0, raw TEXT, event TEXT,
                    PRIMARY KEY(wallet, signature));
                CREATE INDEX IF NOT EXISTS pending_transactions ON transactions(status, slot);
                CREATE TABLE IF NOT EXISTS cohorts (
                    name TEXT PRIMARY KEY, created_at REAL NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS experiments (
                    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, payload TEXT NOT NULL);
            """)

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=10))

    def add_wallet(self, address: str, source: str, history_days: int, maximum: int) -> bool:
        if not valid_address(address):
            raise ValueError("dirección pública de Solana inválida")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM wallets WHERE address=?", (address,)).fetchone():
                return False
            if db.execute("SELECT count(*) FROM wallets").fetchone()[0] >= maximum:
                return False
            now = time.time()
            db.execute(
                "INSERT INTO wallets(address,source,enrolled_at,history_start) VALUES (?,?,?,?)",
                (address, source, now, now - history_days * 86400),
            )
            db.commit()
            return True

    def wallets(self) -> list[dict]:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM wallets ORDER BY last_polled,address").fetchall()
        return [dict(row) | {"state": json.loads(row["state"])} for row in rows]

    def save_page(self, wallet: str, signatures: list[dict], state: dict, now: float) -> None:
        with self.connect() as db:
            for item in signatures:
                db.execute(
                    """INSERT OR IGNORE INTO transactions
                    (wallet,signature,slot,block_time,discovered_at) VALUES (?,?,?,?,?)""",
                    (wallet, item["signature"], item.get("slot"), item.get("blockTime"), now),
                )
            db.execute(
                "UPDATE wallets SET state=?,last_polled=? WHERE address=?",
                (json.dumps(state), now, wallet),
            )
            db.commit()

    def pending(self, limit: int, max_attempts: int) -> list[dict]:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT * FROM (
                SELECT *, row_number() OVER (
                    PARTITION BY wallet ORDER BY attempts,slot,signature) AS wallet_position
                FROM transactions WHERE status='pending' AND attempts<?)
                ORDER BY wallet_position,wallet LIMIT ?""",
                (max_attempts, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_transaction(self, wallet: str, signature: str, raw: dict, event: dict) -> None:
        with self.connect() as db:
            db.execute(
                """UPDATE transactions SET raw=?,event=?,status='complete'
                WHERE wallet=? AND signature=? AND status!='complete'""",
                (json.dumps(raw), json.dumps(event), wallet, signature),
            )
            db.commit()

    def failed_attempt(self, wallet: str, signature: str, maximum: int) -> None:
        with self.connect() as db:
            db.execute(
                """UPDATE transactions SET attempts=attempts+1,
                status=CASE WHEN attempts+1>=? THEN 'unavailable' ELSE 'pending' END
                WHERE wallet=? AND signature=? AND status='pending'""",
                (maximum, wallet, signature),
            )
            db.commit()

    def events(self, wallet: str | None = None) -> list[dict]:
        with self.connect() as db:
            sql = "SELECT event FROM transactions WHERE event IS NOT NULL"
            parameters = ()
            if wallet:
                sql += " AND wallet=?"
                parameters = (wallet,)
            rows = db.execute(sql + " ORDER BY slot,signature", parameters).fetchall()
        return [json.loads(row[0]) for row in rows]

    def status(self) -> dict:
        with self.connect() as db:
            counts = dict(db.execute("SELECT status,count(*) FROM transactions GROUP BY status"))
            wallets = db.execute("SELECT count(*) FROM wallets").fetchone()[0]
            actions = dict(
                db.execute(
                    """SELECT json_extract(event,'$.action'),count(*) FROM transactions
                WHERE event IS NOT NULL GROUP BY 1"""
                )
            )
        return {"wallets": wallets, "transactions": counts, "actions": actions}

    def missing(self, wallet: str) -> int:
        with self.connect() as db:
            return db.execute(
                "SELECT count(*) FROM transactions WHERE wallet=? AND status!='complete'",
                (wallet,),
            ).fetchone()[0]

    def wallet_tx_counts(self, wallet: str) -> dict[str, int]:
        with self.connect() as db:
            return dict(
                db.execute(
                    "SELECT status, count(*) FROM transactions WHERE wallet=? GROUP BY status",
                    (wallet,),
                ).fetchall()
            )

    def redecode_all(self, batch_size: int = 1000) -> dict[str, int]:
        """Re-decodifica por lotes en memoria acotada todas las transacciones crudas guardadas."""
        from .decode import decode_transaction

        checked = 0
        updated = 0
        actions: dict[str, int] = {}
        last_key = ("", "")
        while True:
            with self.connect() as db:
                rows = db.execute(
                    "SELECT wallet, signature, discovered_at, raw, event FROM transactions "
                    "WHERE status='complete' AND raw IS NOT NULL AND (wallet, signature) > (?, ?) "
                    "ORDER BY wallet, signature LIMIT ?",
                    (last_key[0], last_key[1], batch_size),
                ).fetchall()
                if not rows:
                    break
                last_key = (rows[-1][0], rows[-1][1])
                updates = []
                for wallet, signature, discovered_at, raw_txt, old_ev_txt in rows:
                    checked += 1
                    old_ev = json.loads(old_ev_txt) if old_ev_txt else {}
                    observed_at = old_ev.get("observed_at") or discovered_at or time.time()
                    new_ev = decode_transaction(json.loads(raw_txt), wallet, signature, observed_at)
                    act = new_ev["action"]
                    actions[act] = actions.get(act, 0) + 1
                    if new_ev != old_ev:
                        updates.append((json.dumps(new_ev), wallet, signature))
                        updated += 1
                if updates:
                    db.executemany(
                        "UPDATE transactions SET event=? WHERE wallet=? AND signature=?", updates
                    )
                    db.commit()
        return {"checked": checked, "updated": updated, "actions": actions}

    def save_cohort(self, name: str, payload: dict) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO cohorts VALUES (?,?,?)",
                (name, payload["created_at"], json.dumps(payload)),
            )
            db.commit()

    def cohort(self, name: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM cohorts WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ValueError("cohorte inexistente; ejecutar freeze primero")
        return json.loads(row[0])

    def save_experiment(self, payload: dict) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO experiments(created_at,payload) VALUES (?,?)",
                (time.time(), json.dumps(payload)),
            )
            db.commit()
