"""Escritor JSONL y compactador a Parquet."""

import json
import time

import pyarrow.parquet as pq

from memecoin.storage.compact import compact_dir, compact_file
from memecoin.storage.jsonl_writer import JsonlWriter


def _ev(seq: int, t_wall_ns: int, **kw) -> dict:
    base = {
        "schema_version": 1,
        "policy_version": "metadata-v1",
        "run_id": "r",
        "seq": seq,
        "source": "pumpportal",
        "event_type": "token_launch",
        "t_mono_ns": seq * 1000,
        "t_wall_ns": t_wall_ns,
        "clock_offset_ms": 0.5,
        "mint": f"Mint{seq}",
        "metadata_reasons": ["no_telegram"],
        "raw": {"mint": f"Mint{seq}", "nested": {"a": 1}},
    }
    base.update(kw)
    return base


def _drain(writer: JsonlWriter, expected: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while writer.written < expected and time.monotonic() < deadline:
        time.sleep(0.02)


def test_roundtrip_jsonl(tmp_path):
    w = JsonlWriter(tmp_path / "raw", flush_interval_s=0.05)
    w.start()
    eventos = [_ev(i, 1_755_000_000_000_000_000) for i in range(10)]
    for e in eventos:
        assert w.write(e) is True
    _drain(w, 10)
    w.stop()

    files = list((tmp_path / "raw").glob("*.jsonl"))
    assert len(files) == 1
    leidos = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert leidos == eventos


def test_rota_por_fecha_del_evento_no_de_la_escritura(tmp_path):
    """Un evento retrasado en la cola no puede acabar en la partición del día equivocado."""
    w = JsonlWriter(tmp_path / "raw", flush_interval_s=0.05)
    w.start()
    dia1 = 1_755_000_000_000_000_000  # 2025-08-12
    dia2 = dia1 + 86_400 * 1_000_000_000
    w.write(_ev(0, dia1))
    w.write(_ev(1, dia2))
    _drain(w, 2)
    w.stop()
    assert len({p.name for p in (tmp_path / "raw").glob("*.jsonl")}) == 2


def test_cola_llena_descarta_y_cuenta(tmp_path):
    """Perder un evento es malo; bloquear la ingesta es peor. Pero se cuenta."""
    w = JsonlWriter(tmp_path / "raw", queue_maxsize=2)  # sin start(): nadie consume
    assert w.write(_ev(0, 1_755_000_000_000_000_000)) is True
    assert w.write(_ev(1, 1_755_000_000_000_000_000)) is True
    assert w.write(_ev(2, 1_755_000_000_000_000_000)) is False
    assert w.dropped == 1


def test_compact_a_parquet_conserva_raw(tmp_path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    src = raw_dir / "2025-08-12.jsonl"
    eventos = [_ev(i, 1_755_000_000_000_000_000) for i in range(5)]
    src.write_text(
        "\n".join(json.dumps(e, sort_keys=True) for e in eventos) + "\n", encoding="utf-8"
    )

    res = compact_file(src, tmp_path / "parquet")
    assert res["status"] == "ok" and res["rows"] == 5

    out = tmp_path / "parquet" / "date=2025-08-12" / "events.parquet"
    table = pq.read_table(out)
    assert table.num_rows == 5
    # `raw` viaja como cadena JSON: esquema estable frente a cambios de su API.
    assert json.loads(table.to_pylist()[0]["raw_json"]) == eventos[0]["raw"]
    assert table.to_pylist()[0]["metadata_reasons"] == ["no_telegram"]
    # El JSONL NO se borra: es la fuente de verdad.
    assert src.exists()


def test_compact_es_idempotente(tmp_path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    src = raw_dir / "2025-08-12.jsonl"
    src.write_text(json.dumps(_ev(0, 1_755_000_000_000_000_000)) + "\n", encoding="utf-8")

    assert compact_file(src, tmp_path / "parquet")["status"] == "ok"
    assert compact_file(src, tmp_path / "parquet")["status"] == "skipped"
    assert compact_file(src, tmp_path / "parquet", overwrite=True)["status"] == "ok"
    assert not list((tmp_path / "parquet").glob("**/*.tmp"))


def test_compact_sobrevive_a_una_linea_truncada(tmp_path):
    """Un apagado a mitad de escritura no puede impedir compactar el resto del día."""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    src = raw_dir / "2025-08-12.jsonl"
    ok = json.dumps(_ev(0, 1_755_000_000_000_000_000))
    src.write_text(f'{ok}\n{{"truncado": \n', encoding="utf-8")

    res = compact_file(src, tmp_path / "parquet")
    assert res["rows"] == 1 and res["malformed"] == 1


def test_compact_dir_no_toca_el_fichero_de_hoy(tmp_path):
    """El fichero del día en curso se sigue escribiendo: compactarlo daría un Parquet parcial."""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    hoy = time.strftime("%Y-%m-%d", time.gmtime())
    (raw_dir / f"{hoy}.jsonl").write_text(
        json.dumps(_ev(0, int(time.time() * 1e9))) + "\n", encoding="utf-8"
    )
    assert compact_dir(raw_dir, tmp_path / "parquet") == []
    assert len(compact_dir(raw_dir, tmp_path / "parquet", skip_today=False)) == 1
