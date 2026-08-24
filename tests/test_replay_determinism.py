"""El test que sostiene ADR-0007.

Si esto se rompe, cualquier backtest posterior es sospechoso: significaría que el código de hoy
no reproduce lo que el sistema decidió ayer, y los Sprints 5-6 estarían midiendo una
reconstrucción en vez del sistema.
"""

from memecoin.clock import ClockReading
from memecoin.events import to_json_line
from memecoin.pipeline import Pipeline
from memecoin.replay.runner import rederive, verify_determinism


def _grabar(raw_messages, clock_reading) -> list[dict]:
    """Simula una sesión en vivo: deriva y 'registra' los eventos."""
    pipe = Pipeline(run_id="run-fixture")
    return [e for m in raw_messages for e in pipe.process_message(m, clock_reading)]


def test_rederivar_reproduce_bit_a_bit(raw_messages, clock_reading):
    grabados = _grabar(raw_messages, clock_reading)
    report = verify_determinism(grabados)
    assert report.checked > 0, "el fixture no produjo eventos rederivables"
    assert report.mismatched == 0, report.first_mismatch
    assert report.ok


def test_rederivar_dos_veces_da_lo_mismo(raw_messages, clock_reading):
    grabados = _grabar(raw_messages, clock_reading)
    for ev in grabados:
        a, b = rederive(ev), rederive(ev)
        if a is None:
            continue
        assert to_json_line(a) == to_json_line(b)


def test_la_derivacion_no_depende_del_reloj_del_sistema(raw_messages):
    """Dos ejecuciones con el mismo reloj registrado dan lo mismo aunque pase el tiempo real."""
    c = ClockReading(t_mono_ns=42, t_wall_ns=1_700_000_000_000_000_000, clock_offset_ms=None)
    a = to_json_line(Pipeline(run_id="r").process_message(raw_messages[1], c)[0])
    b = to_json_line(Pipeline(run_id="r").process_message(raw_messages[1], c)[0])
    assert a == b


def test_eventos_no_rederivables_se_saltan_no_fallan(clock_reading):
    """Huecos y lag no tienen payload de token: se cuentan como omitidos, no como fallo."""
    gap = {"event_type": "connection_gap", "gap_ms": 1234.0, "run_id": "r", "seq": 0}
    report = verify_determinism([gap])
    assert report.skipped == 1
    assert report.checked == 0
    assert rederive(gap) is None


def test_detecta_una_derivacion_alterada(raw_messages, clock_reading):
    """Comprobación de que el test sirve para algo: si el evento cambia, tiene que saltar."""
    grabados = _grabar(raw_messages, clock_reading)
    lanzamiento = next(e for e in grabados if e["event_type"] == "token_launch")
    alterado = dict(lanzamiento)
    alterado["symbol"] = "ALTERADO"
    report = verify_determinism([alterado])
    assert report.mismatched == 1
    assert report.first_mismatch is not None
