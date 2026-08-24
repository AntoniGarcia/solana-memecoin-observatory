"""Runner de replay — la mitad que cobra la inversión de ADR-0007.

Hace dos cosas:

1. **Verifica la fidelidad del replay** (`verify_determinism`). Toma cada evento registrado,
   vuelve a derivarlo desde su `raw` con su `ClockReading` y su `seq` originales, y comprueba
   que sale **exactamente lo mismo**, byte a byte sobre la serialización canónica.

   Si esta comprobación falla, cualquier backtest posterior es sospechoso: significaría que el
   código de hoy no reproduce lo que el sistema decidió ayer. Por eso es un test permanente y no
   una utilidad de diagnóstico.

2. **Reprocesa datos históricos con lógica nueva** (`rederive_all`). Como `raw` está intacto, se
   pueden recalcular features sobre semanas de datos ya capturados sin volver a capturarlos.
   Es lo que permite añadir una feature en la semana 6 y tenerla disponible desde la semana 1.

En los Sprints 5-6 aquí se enchufan la política de decisión, el motor de posiciones y el brazo
de control ([ADR-0010](../../docs/adr/0010-brazo-control-aleatorio.md)), sin tocar nada de lo
anterior.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from dataclasses import dataclass

from ..clock import ClockReading
from ..events import EV_TOKEN_LAUNCH, EV_TOKEN_MIGRATION, to_json_line
from ..filters import metadata as metadata_filter
from ..logging_setup import get_logger, setup_logging
from ..pipeline import Pipeline
from .source import iter_jsonl_dir

log = get_logger(__name__)

_REDERIVABLE = {EV_TOKEN_LAUNCH, EV_TOKEN_MIGRATION}


@dataclass
class DeterminismReport:
    checked: int = 0
    identical: int = 0
    mismatched: int = 0
    skipped: int = 0
    first_mismatch: dict | None = None

    @property
    def ok(self) -> bool:
        return self.mismatched == 0 and self.checked > 0

    def to_dict(self) -> dict:
        return {
            "checked": self.checked,
            "identical": self.identical,
            "mismatched": self.mismatched,
            "skipped": self.skipped,
            "ok": self.ok,
        }


def rederive(
    event: dict, thresholds: metadata_filter.MetadataThresholds | None = None
) -> dict | None:
    """Vuelve a derivar un evento desde su propio `raw`, con su reloj y su `seq` originales.

    Devuelve `None` si el evento no es rederivable (huecos, lag, acuses: no tienen payload de
    token del que partir).
    """
    if event.get("event_type") not in _REDERIVABLE:
        return None
    raw = event.get("raw")
    if not isinstance(raw, dict):
        return None

    clock = ClockReading.from_dict(event)
    pipeline = Pipeline(
        run_id=event.get("run_id", ""),
        thresholds=thresholds,
        source=event.get("source", "pumpportal"),
        start_seq=int(event.get("seq", 0)),
    )
    produced = pipeline.process_message(raw, clock)
    return produced[0] if produced else None


def verify_determinism(
    events: Iterable[dict],
    thresholds: metadata_filter.MetadataThresholds | None = None,
    limit: int | None = None,
) -> DeterminismReport:
    """Comprueba que rederivar produce bytes idénticos a lo registrado."""
    report = DeterminismReport()
    for ev in events:
        if limit is not None and report.checked >= limit:
            break
        again = rederive(ev, thresholds)
        if again is None:
            report.skipped += 1
            continue
        report.checked += 1
        if to_json_line(again) == to_json_line(ev):
            report.identical += 1
        else:
            report.mismatched += 1
            if report.first_mismatch is None:
                report.first_mismatch = {
                    "mint": ev.get("mint"),
                    "seq": ev.get("seq"),
                    "original": to_json_line(ev)[:1500],
                    "rederived": to_json_line(again)[:1500],
                }
    return report


def rederive_all(
    events: Iterable[dict],
    thresholds: metadata_filter.MetadataThresholds | None = None,
) -> Iterable[dict]:
    """Reprocesa eventos históricos con la lógica actual. Los no rederivables pasan tal cual."""
    for ev in events:
        again = rederive(ev, thresholds)
        yield again if again is not None else ev


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Arnés de replay (ADR-0007)")
    parser.add_argument("--raw-dir", default="data/raw")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Comprueba que el replay reproduce los eventos registrados bit a bit",
    )
    args = parser.parse_args(argv)
    setup_logging()

    if args.verify:
        report = verify_determinism(iter_jsonl_dir(args.raw_dir), limit=args.limit)
        log.info("replay_determinism", extra=report.to_dict())
        if report.first_mismatch:
            log.error("replay_mismatch", extra=report.first_mismatch)
        if report.checked == 0:
            log.warning("replay_no_events", extra={"raw_dir": args.raw_dir})
            return 2
        return 0 if report.ok else 1

    count = sum(1 for _ in rederive_all(iter_jsonl_dir(args.raw_dir)))
    log.info("replay_done", extra={"events": count})
    return 0


if __name__ == "__main__":
    sys.exit(main())
