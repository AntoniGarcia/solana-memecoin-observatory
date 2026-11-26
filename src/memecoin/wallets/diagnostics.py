"""Diagnóstico local: separa datos pendientes de límites del decodificador."""

import time
from collections import Counter


def diagnose(store):
    rows = []
    for wallet in store.wallets():
        events = store.events(wallet["address"])
        reasons = Counter(
            ev.get("reason", "unspecified") for ev in events if ev["action"] == "UNKNOWN"
        )
        with store.connect() as db:
            pending = dict(
                db.execute(
                    "SELECT status,count(*) FROM transactions WHERE wallet=? GROUP BY status",
                    (wallet["address"],),
                )
            )
        times = [e["block_time"] for e in events if e.get("block_time") is not None]
        rows.append(
            {
                "wallet": wallet["address"],
                "transactions": pending,
                "history_complete": bool(wallet["state"].get("history_complete")),
                "scan_pending": bool(wallet["state"].get("before")),
                "history_start": wallet["history_start"],
                "oldest_downloaded": min(times) if times else None,
                "newest_downloaded": max(times) if times else None,
                "unknown_reasons": dict(reasons),
                "examples": [
                    {"signature": e["signature"], "reason": e.get("reason")}
                    for e in events
                    if e["action"] == "UNKNOWN"
                ][:3],
            }
        )
    return {
        "as_of": time.time(),
        "wallets": rows,
        "note": "UNKNOWN no equivale a pérdida ni fraude; no se convierte en beneficio.",
    }
