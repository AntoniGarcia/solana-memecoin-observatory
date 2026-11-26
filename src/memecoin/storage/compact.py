"""Compactación JSONL → Parquet particionado por día (ARQUITECTURA.md §4 Sprint 1).

Decisiones de esquema que importan:

- **`raw` se guarda como cadena JSON, no como estructura anidada.** Si se dejara anidado,
  pyarrow infiere un esquema distinto cada día según los campos que PumpPortal haya enviado, y
  una consulta DuckDB sobre varios días falla al unificar esquemas. Guardarlo como texto hace el
  dataset estable frente a cambios de su API — y DuckDB sabe parsear JSON de una columna cuando
  haga falta. Es la diferencia entre un dataset que se puede leer en la semana 8 y uno que no.
- **Columnas explícitas para los campos derivados**, que son los que se consultan.
- **Idempotente y atómico**: se escribe a `.tmp` y se renombra. Un `.parquet` a medias por un
  corte de luz es peor que no tenerlo.
- **No borra el JSONL.** El fichero crudo es la fuente de verdad; el Parquet es una vista
  optimizada. Borrar el original para ahorrar disco es la clase de optimización que se lamenta
  una sola vez.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from ..logging_setup import get_logger, setup_logging

log = get_logger(__name__)

# Columnas planas del dataset. Sólo aditivo: añadir al final, nunca renombrar (ADR-0007).
_COLUMNS: list[tuple[str, pa.DataType]] = [
    ("schema_version", pa.int32()),
    ("policy_version", pa.string()),
    ("run_id", pa.string()),
    ("seq", pa.int64()),
    ("source", pa.string()),
    ("event_type", pa.string()),
    ("t_mono_ns", pa.int64()),
    ("t_wall_ns", pa.int64()),
    ("clock_offset_ms", pa.float64()),
    ("slot", pa.int64()),
    ("mint", pa.string()),
    ("creator", pa.string()),
    ("name", pa.string()),
    ("symbol", pa.string()),
    ("uri", pa.string()),
    ("signature", pa.string()),
    ("pool", pa.string()),
    ("telegram", pa.string()),
    ("twitter", pa.string()),
    ("website", pa.string()),
    ("socials_resolved", pa.bool_()),
    ("socials_source", pa.string()),
    ("name_len", pa.int32()),
    ("symbol_len", pa.int32()),
    ("extraction_ok", pa.bool_()),
    ("metadata_decision", pa.string()),
    ("metadata_reasons", pa.list_(pa.string())),
    ("has_telegram", pa.bool_()),
    ("has_twitter", pa.bool_()),
    ("has_website", pa.bool_()),
    ("gap_ms", pa.float64()),
    ("attempt", pa.int32()),
    ("reason", pa.string()),
    ("disconnect_t_mono_ns", pa.int64()),
    ("disconnect_t_wall_ns", pa.int64()),
    ("queue_name", pa.string()),
    ("dropped_total", pa.int64()),
    ("dropped_since_last", pa.int64()),
    ("lag_p50_ms", pa.float64()),
    ("lag_p99_ms", pa.float64()),
    ("lag_max_ms", pa.float64()),
    ("fetch_ms", pa.float64()),
    ("error", pa.string()),
    # --- Sprint 2: screening on-chain. Aditivo, al final (ADR-0007).
    ("screening_ok", pa.bool_()),
    ("screening_error", pa.string()),
    ("screening_ms", pa.float64()),
    ("screening_inclusion_prob", pa.float64()),
    ("mint_authority", pa.string()),
    ("freeze_authority", pa.string()),
    ("supply", pa.int64()),
    ("decimals", pa.int32()),
    ("token_program", pa.string()),
    ("is_token_2022", pa.bool_()),
    ("extensions", pa.list_(pa.string())),
    ("n_largest_accounts", pa.int32()),
    ("n_owners_resueltos", pa.int32()),
    ("curve_balance", pa.int64()),
    ("circulating_supply", pa.int64()),
    ("circulating_pct", pa.float64()),
    ("top10_pct_by_owner", pa.float64()),
    ("concentration_status", pa.string()),
    ("conc_owners_distintos", pa.int32()),
    ("conc_excluido_curva_y_vaults", pa.int64()),
    ("conc_sin_owner_resuelto", pa.int64()),
    ("rules_decision", pa.string()),
    ("rules_reasons", pa.list_(pa.string())),
    ("rules_sanity_alerts", pa.list_(pa.string())),
    # Espera real y espera pedida. Con estas dos se recalibra `delay_s` desde la propia tabla:
    # tasa de fallo contra tiempo esperado, en vez de elegir el número por intuición.
    ("screening_waited_ms", pa.float64()),
    ("screening_delay_s", pa.float64()),
    # `top10_pct_by_owner` se satura a 1,0 cuando hay <= top_n owners, que en t+30s es el caso
    # normal. Estas dos son las que conservan varianza: el reparto real y si el instrumento
    # llegaba al fondo o no.
    ("top1_pct_by_owner", pa.float64()),
    ("conc_saturado", pa.bool_()),
    ("conc_top1", pa.int64()),
    # --- Registro contrafactual, Sprint 3 (una fila por mint x checkpoint) ---
    ("checkpoint", pa.string()),
    ("edad_real_s", pa.float64()),
    ("price_ok", pa.bool_()),
    ("price_error", pa.string()),
    ("price_sol", pa.float64()),
    ("market_cap_sol", pa.float64()),
    ("sol_recaudado", pa.float64()),
    ("bonding_curve_key", pa.string()),
    ("curve_virtual_token_reserves", pa.int64()),
    ("curve_virtual_sol_reserves", pa.int64()),
    ("curve_real_token_reserves", pa.int64()),
    ("curve_real_sol_reserves", pa.int64()),
    ("curve_token_total_supply", pa.int64()),
    ("curve_complete", pa.bool_()),
    ("curve_quote_currency", pa.string()),
    ("curve_owner", pa.string()),
    ("curve_decoder_version", pa.string()),
    ("curve_creator_fee_bps", pa.int64()),
    ("top10_pct_total_supply", pa.float64()),
    ("top1_pct_total_supply", pa.float64()),
    ("prefilter_decision", pa.string()),
    ("prefilter_reasons", pa.list_(pa.string())),
    ("is_mayhem_mode", pa.bool_()),
    ("dev_sol_amount", pa.float64()),
    ("uri_host", pa.string()),
    ("creator_prior_launches", pa.int64()),
    ("creator_prior_graduations", pa.int64()),
    ("proven_creator", pa.bool_()),
    ("raw_json", pa.string()),
]

SCHEMA = pa.schema(_COLUMNS)


def _row_from_event(ev: dict) -> dict[str, Any]:
    """Proyecta un evento al esquema plano. Lo que no encaja sobrevive dentro de `raw_json`."""
    row: dict[str, Any] = {}
    for name, _dtype in _COLUMNS:
        if name == "raw_json":
            continue
        row[name] = ev.get(name)
    raw = ev.get("raw")
    row["raw_json"] = (
        json.dumps(raw, sort_keys=True, ensure_ascii=False) if raw is not None else None
    )
    return row


def compact_file(
    jsonl_path: Path, parquet_dir: Path, overwrite: bool = False, batch_size: int = 25_000
) -> dict:
    """Compacta un JSONL diario a Parquet por lotes acotados en memoria."""
    date_str = jsonl_path.stem
    out_dir = parquet_dir / f"date={date_str}"
    out_path = out_dir / "events.parquet"
    tmp_path = out_dir / "events.parquet.tmp"

    if out_path.exists() and not overwrite:
        log.info("compact_skipped_exists", extra={"path": str(out_path)})
        return {"date": date_str, "status": "skipped", "rows": 0}

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_path.unlink(missing_ok=True)
    batch: list[dict] = []
    total_rows = 0
    malformed = 0
    writer: pq.ParquetWriter | None = None
    try:
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    batch.append(_row_from_event(json.loads(line)))
                except (ValueError, TypeError):
                    malformed += 1
                    continue
                if len(batch) >= batch_size:
                    if writer is None:
                        writer = pq.ParquetWriter(tmp_path, schema=SCHEMA, compression="zstd")
                    writer.write_table(pa.Table.from_pylist(batch, schema=SCHEMA))
                    total_rows += len(batch)
                    batch.clear()
        if batch:
            if writer is None:
                writer = pq.ParquetWriter(tmp_path, schema=SCHEMA, compression="zstd")
            writer.write_table(pa.Table.from_pylist(batch, schema=SCHEMA))
            total_rows += len(batch)
            batch.clear()
    finally:
        if writer is not None:
            writer.close()

    if total_rows == 0:
        tmp_path.unlink(missing_ok=True)
        log.warning("compact_empty", extra={"file": str(jsonl_path)})
        return {"date": date_str, "status": "empty", "rows": 0, "malformed": malformed}

    verify_rows = pq.read_metadata(tmp_path).num_rows
    if verify_rows != total_rows:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"verificación fallida: {verify_rows} filas escritas != {total_rows}")

    tmp_path.replace(out_path)  # atómico dentro del mismo sistema de ficheros
    log.info(
        "compact_ok",
        extra={
            "date": date_str,
            "rows": total_rows,
            "malformed": malformed,
            "path": str(out_path),
        },
    )
    return {"date": date_str, "status": "ok", "rows": total_rows, "malformed": malformed}


def compact_dir(
    raw_dir: str | Path,
    parquet_dir: str | Path,
    skip_today: bool = True,
    overwrite: bool = False,
) -> list[dict]:
    """Compacta todos los JSONL del directorio. Por defecto no toca el fichero del día en curso."""
    import time

    raw = Path(raw_dir)
    out = Path(parquet_dir)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    results = []
    for path in sorted(raw.glob("*.jsonl")):
        if skip_today and path.stem == today:
            continue
        results.append(compact_file(path, out, overwrite=overwrite))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compacta JSONL diario a Parquet particionado")
    parser.add_argument("--raw-dir", default="data/raw")
    parser.add_argument("--parquet-dir", default="data/parquet")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument(
        "--include-today",
        action="store_true",
        help="Compacta también el fichero del día en curso (que aún se está escribiendo)",
    )
    args = parser.parse_args(argv)

    setup_logging()
    results = compact_dir(
        args.raw_dir,
        args.parquet_dir,
        skip_today=not args.include_today,
        overwrite=args.overwrite,
    )
    total = sum(r.get("rows", 0) for r in results)
    log.info("compact_done", extra={"files": len(results), "rows_total": total})
    return 0


if __name__ == "__main__":
    sys.exit(main())
