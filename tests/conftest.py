import json
from pathlib import Path

import pytest

from memecoin.clock import ClockReading

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def raw_messages() -> list:
    """Mensajes crudos tal como llegarían del WebSocket."""
    lines = (FIXTURES / "pumpportal_events.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture
def clock_reading() -> ClockReading:
    """Lectura de reloj fija: la pureza de ADR-0007 exige que el reloj sea un parámetro."""
    return ClockReading(
        t_mono_ns=1_000_000_000, t_wall_ns=1_755_000_000_000_000_000, clock_offset_ms=1.25
    )
