"""Fuentes de eventos registrados para el replay.

El runner de replay consume exactamente los mismos objetos que el de ingesta en vivo, sólo que
salen de un fichero en vez de un socket. Ésa es toda la diferencia entre los dos modos, y es a
propósito (ADR-0007).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def iter_jsonl(path: str | Path) -> Iterator[dict]:
    """Itera eventos de un JSONL. Salta líneas malformadas sin abortar el fichero."""
    p = Path(path)
    with p.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except (ValueError, TypeError):
                # Una línea truncada por un apagado no puede impedir leer el resto del día.
                continue
            del lineno


def iter_jsonl_dir(directory: str | Path, pattern: str = "*.jsonl") -> Iterator[dict]:
    """Itera todos los JSONL de un directorio, en orden cronológico por nombre de fichero."""
    for path in sorted(Path(directory).glob(pattern)):
        yield from iter_jsonl(path)


def iter_parquet(directory: str | Path) -> Iterator[dict]:
    """Itera eventos desde Parquet particionado, reconstruyendo `raw` desde `raw_json`.

    Se importa pyarrow aquí dentro para que el replay sobre JSONL no lo necesite.
    """
    import pyarrow.parquet as pq

    root = Path(directory)
    for part in sorted(root.glob("date=*/events.parquet")):
        table = pq.read_table(part)
        for row in table.to_pylist():
            raw_json = row.pop("raw_json", None)
            if raw_json:
                try:
                    row["raw"] = json.loads(raw_json)
                except (ValueError, TypeError):
                    row["raw"] = None
            yield row


def filter_events(events: Iterator[dict], event_types: set[str] | None = None) -> Iterator[Any]:
    """Filtra por tipo de evento. `None` deja pasar todo."""
    for ev in events:
        if event_types is None or ev.get("event_type") in event_types:
            yield ev
