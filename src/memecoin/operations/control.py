import asyncio
import json
import os
import time
from pathlib import Path


def stopping(path):
    return bool(path and Path(path).exists())


async def sleep_or_stop(seconds, path=None):
    deadline = time.monotonic() + seconds
    while not stopping(path):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(remaining, 1))
    return True


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def read_state(path):
    """El estado es informativo: un apagado no debe bloquear la recuperación."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("status") not in {"running", "stopped"}:
            return {"status": "unreadable", "reason": "invalid_schema"}
        return value
    except FileNotFoundError:
        return {"status": "missing"}
    except (ValueError, UnicodeError):
        return {"status": "unreadable", "reason": "invalid_json"}
