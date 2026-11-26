"""Update prospective v2 weekly paper portfolios continuously without resetting mid-week."""

import json
import time
from pathlib import Path

from paper_evidence import HOUR, epoch, replay

WEEK = 7 * 86400
V2_INCEPTION = epoch("2026-11-26T18:00")
now_hour = int((time.time() - 600) // HOUR) * HOUR
directory = Path("data/operations/reports")


def _write_if_ready(prefix: str, start: int, end: int) -> None:
    if end <= start:
        return
    path = directory / f"{prefix}-{start}-{end}.json"
    if path.exists():
        return
    if any(
        not (directory / f"filters-news-{h}-{h + HOUR}.json").exists()
        for h in range(start, end, HOUR)
    ):
        raise SystemExit("Waiting for hourly coverage reports")
    report = replay(Path.cwd(), start, end)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2))
    tmp.replace(path)


if now_hour > V2_INCEPTION:
    # Evaluar el bloque semanal prospectivo en curso desde el corte v2.
    elapsed = now_hour - V2_INCEPTION
    current_idx = max(0, (elapsed - 1) // WEEK)
    if current_idx > 0:
        prev_start = V2_INCEPTION + (current_idx - 1) * WEEK
        _write_if_ready("paper-forward-v2", prev_start, prev_start + WEEK)
    cur_start = V2_INCEPTION + current_idx * WEEK
    cur_end = min(now_hour, cur_start + WEEK)
    _write_if_ready("paper-forward-v2", cur_start, cur_end)
