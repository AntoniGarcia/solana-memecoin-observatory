"""Logging estructurado en JSON a stdout — implementa ADR-0011.

El código de aplicación **no sabe nada de journald ni de systemd**: escribe JSON a stdout y el
supervisor decide qué hacer con él (Docker en desarrollo, journald vía systemd en producción).
Eso es lo que permite que el mismo binario corra en los dos sitios sin condicionales.

JSON y no texto porque estos logs se consultan después con DuckDB junto al resto de los datos.
Implementado con stdlib: son treinta líneas y ahorra una dependencia (ADR-0011).
"""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

# Atributos internos de LogRecord: todo lo que no esté aquí es campo del usuario y se emite.
_RESERVED = {
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "module",
    "msecs",
    "message",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "stack_info",
    "thread",
    "threadName",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    """Una línea JSON por registro, con los campos de `extra=` al mismo nivel."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)[:4000]
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO") -> None:
    """Configura el logging raíz. Idempotente: llamarlo dos veces no duplica handlers."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    # websockets es locuaz en DEBUG y ahoga nuestros propios eventos.
    logging.getLogger("websockets").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
