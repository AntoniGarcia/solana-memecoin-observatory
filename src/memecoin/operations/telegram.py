"""Envío opcional y cola durable para avisos a un único chat configurado."""

import hashlib
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path


@dataclass(frozen=True)
class Delivery:
    status: str
    retry_after: float = 60


def configured(cfg):
    return bool(cfg.telegram_enabled and cfg.telegram_bot_token and cfg.telegram_chat_id)


def reload_settings(cfg, path):
    if not path or not Path(path).exists():
        return cfg
    values = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key.strip().startswith("MEMECOIN__HEALTH__"):
            continue
        key = key.strip().removeprefix("MEMECOIN__HEALTH__").lower()
        if key in {"telegram_enabled", "telegram_bot_token", "telegram_chat_id"}:
            value = value.strip().strip("\"'")
            values[key] = (
                value.lower() in {"1", "true", "yes"} if key == "telegram_enabled" else value
            )
    return replace(cfg, **values)


async def send(client, cfg, text):
    if not configured(cfg):
        return Delivery("disabled")
    try:
        response = await client.post(
            f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage",
            json={
                "chat_id": cfg.telegram_chat_id,
                "text": text[:4000],
                "link_preview_options": {"is_disabled": True},
            },
        )
        body = response.json()
        if response.status_code == 200 and body.get("ok") is True:
            return Delivery("sent")
        code = body.get("error_code", response.status_code)
        if code == 429:
            delay = max(60, float(body.get("parameters", {}).get("retry_after", 60)))
            if not math.isfinite(delay):
                delay = 60
            return Delivery("retry", delay)
        return Delivery("blocked" if code in {400, 401, 403, 404} else "retry")
    except Exception:
        # HTTP errors contain the bot token in their URL. Never log exception text.
        return Delivery("retry")


class Outbox:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS target (id INTEGER PRIMARY KEY, digest TEXT);
                CREATE TABLE IF NOT EXISTS state (code TEXT PRIMARY KEY, detail TEXT);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, created REAL, text TEXT, status TEXT DEFAULT 'pending',
                    attempts INTEGER DEFAULT 0, next_attempt REAL DEFAULT 0);
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def retry_blocked(self):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE messages SET status='pending',next_attempt=0 WHERE status='blocked'")

    def sync(self, cfg, alerts, now):
        if not configured(cfg):
            return
        digest = hashlib.sha256(
            (cfg.telegram_bot_token + "\0" + cfg.telegram_chat_id).encode()
        ).hexdigest()
        current = {a["code"]: a["detail"] for a in alerts}
        with closing(self.connect()) as db, db:
            previous_target = db.execute("SELECT digest FROM target WHERE id=1").fetchone()
            if previous_target != (digest,):
                db.execute(
                    "UPDATE messages SET status='expired' WHERE status IN ('pending','blocked')"
                )
                db.execute("DELETE FROM state")
                db.execute("INSERT OR REPLACE INTO target VALUES (1,?)", (digest,))
            previous = dict(db.execute("SELECT code,detail FROM state"))
            for code in sorted(previous.keys() | current.keys()):
                if previous.get(code) == current.get(code):
                    continue
                label = "RECUPERADO" if code not in current else "AVISO"
                text = f"Memecoin — {label}\n{code}\n{current.get(code, previous.get(code))}"
                if label == "RECUPERADO":
                    text = (
                        f"Memecoin — RECUPERADO\n{code}\nLa condición de fallo ya no está activa."
                    )
                db.execute("INSERT INTO messages(created,text) VALUES (?,?)", (now, text))
            db.execute("DELETE FROM state")
            db.executemany("INSERT INTO state VALUES (?,?)", current.items())
            db.execute(
                "UPDATE messages SET status='expired' WHERE status='pending' AND created<?",
                (now - 86400,),
            )

    async def deliver(self, client, cfg, now):
        if not configured(cfg):
            return {"status": "disabled" if not cfg.telegram_enabled else "missing_configuration"}
        with closing(self.connect()) as db:
            db.row_factory = sqlite3.Row
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM messages WHERE status='pending' AND next_attempt<=? "
                    "ORDER BY id LIMIT 3",
                    (now,),
                )
            ]
        for row in rows:
            result = await send(client, cfg, f"Aviso #{row['id']}\n{row['text']}")
            attempts = row["attempts"] + 1
            delay = max(result.retry_after, min(3600, 60 * 2 ** min(attempts - 1, 6)))
            status = "pending" if result.status == "retry" else result.status
            with closing(self.connect()) as db, db:
                db.execute(
                    "UPDATE messages SET status=?,attempts=?,next_attempt=? WHERE id=?",
                    (status, attempts, now + delay, row["id"]),
                )
            # Respect rate limits and avoid trying the next message on a broken connection.
            if status != "sent":
                with closing(self.connect()) as db, db:
                    db.execute(
                        "UPDATE messages SET next_attempt=max(next_attempt,?) "
                        "WHERE status='pending'",
                        (now + delay,),
                    )
                break
        with closing(self.connect()) as db:
            counts = dict(db.execute("SELECT status,count(*) FROM messages GROUP BY status"))
        return {"status": "blocked" if counts.get("blocked") else "enabled", "messages": counts}
