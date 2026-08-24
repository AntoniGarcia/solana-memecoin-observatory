#!/usr/bin/env python
"""Análisis del Sprint 1 — responde las preguntas que el sprint existe para responder.

ARQUITECTURA.md §4 Sprint 1 fija un análisis **obligatorio**:

    "¿qué fracción de tus lanzamientos tiene Telegram? El paper predice que ese subconjunto
     gradúa 8,94× más. Verifícalo con tus datos. Si no se reproduce, tu pipeline de datos tiene
     un bug — averígualo antes de seguir."

Este script lo hace, más las tres cosas que el sprint necesita para decidir lo siguiente:

1. **Ritmo de lanzamientos** → insumo directo del presupuesto de créditos de ADR-0001.
2. **Cobertura de socials** → cierra ADR-0012 con un dato.
3. **Lift de Telegram con intervalo de confianza** → el análisis obligatorio.
4. **Salud de la captura**: huecos de reconexión, lag del event loop, eventos descartados.

Tres cuidados metodológicos que un `GROUP BY` ingenuo se salta:

- **Censura por la derecha.** Un token lanzado cinco minutos antes del final de la ventana no ha
  tenido tiempo de graduar. Contarlo como "no graduó" sesga la tasa hacia abajo, y más en el
  grupo con más lanzamientos recientes. Se excluyen los lanzamientos sin `--min-observation-min`
  de seguimiento.
- **Los no resueltos no son "sin Telegram"** (ADR-0012). Se excluyen del cálculo del lift y se
  reporta la cobertura por separado.
- **Intervalo de confianza, no número puntual.** Un lift de 8,9 con IC [1,2 – 65] y otro con
  IC [7,1 – 11,2] no son el mismo hallazgo. El IC del riesgo relativo va por el método de Katz
  (normal sobre el logaritmo) y las proporciones por Wilson, que se comporta bien con tasas bajas.

Uso:
    python scripts/analyze_sprint1.py --raw-dir data/raw
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from memecoin.stats import risk_ratio_ci, wilson_ci

try:
    import duckdb
except ImportError:  # pragma: no cover
    print("Falta duckdb. Instala el extra: pip install -e '.[analysis]'", file=sys.stderr)
    raise SystemExit(2) from None

NS_PER_MIN = 60_000_000_000
NS_PER_HOUR = 3_600_000_000_000


def _hora_utc(ns: int) -> str:
    """Etiqueta de hora UTC, en el mismo formato que agrupa DuckDB."""
    return datetime.fromtimestamp(ns / 1e9, tz=UTC).strftime("%Y-%m-%d %H")


# --- Carga ---------------------------------------------------------------------------------


def connect(raw_dir: str, use_parquet: bool) -> duckdb.DuckDBPyConnection:
    """Crea la vista `ev`. Por defecto se lee el JSONL, que es la fuente de verdad.

    El compactador nunca borra el JSONL, así que leer ambos duplicaría filas. Se elige uno.
    """
    con = duckdb.connect()
    if use_parquet:
        src = f"read_parquet('{raw_dir}/date=*/events.parquet', union_by_name=true)"
    else:
        pattern = str(Path(raw_dir) / "*.jsonl").replace("\\", "/")
        src = (
            f"read_json('{pattern}', format='newline_delimited', "
            "union_by_name=true, ignore_errors=true, maximum_object_size=20000000)"
        )
    con.execute(f"CREATE VIEW ev AS SELECT * FROM {src}")
    return con


def _cols(con) -> set[str]:
    return {r[0] for r in con.execute("DESCRIBE ev").fetchall()}


def _has(con, *names) -> bool:
    c = _cols(con)
    return all(n in c for n in names)


# --- Secciones del informe -------------------------------------------------------------------


def section_volumen(con) -> dict:
    """Ritmo de lanzamientos: el número del que depende el presupuesto de ADR-0001."""
    total, first_ns, last_ns = con.execute(
        "SELECT count(*), min(t_wall_ns), max(t_wall_ns) FROM ev WHERE event_type = 'token_launch'"
    ).fetchone()
    if not total:
        return {"lanzamientos": 0}

    # El tiempo OBSERVADO no es `max - min`. Entre dos sesiones de escucha el listener está
    # apagado y no llega nada, así que contar ese hueco como observación divide el ritmo por el
    # tiempo que el proceso estuvo muerto. Medido el 2026-08-24: 75 h de span contra ~5 h reales
    # daba 2.224 lanz/día en vez de ~50.000, y —lo que importa— hacía que la alarma de
    # presupuesto de ADR-0001 dijera "cabe en el tier gratuito" cuando no cabe ni de lejos.
    # El error va en la dirección que te tranquiliza, que es la que no perdona.
    intervalos = [
        (r[0], r[1])
        for r in con.execute(
            "SELECT min(t_wall_ns), max(t_wall_ns) FROM ev WHERE run_id IS NOT NULL GROUP BY run_id"
        ).fetchall()
        if r[0] is not None and r[1] is not None
    ]
    observado_min = sum((b - a) / NS_PER_MIN for a, b in intervalos)
    span_min = (last_ns - first_ns) / NS_PER_MIN or 1
    observado_min = observado_min or span_min
    por_dia = total / (observado_min / 1440)
    por_hora = con.execute(
        """
        -- `AT TIME ZONE 'UTC'` no es opcional: sin él DuckDB rinde la hora en la zona de la
        -- sesión, y el perfil diurno saldría desplazado y etiquetado como si fuera UTC, que es
        -- el resto del proyecto. Además rompe el cruce con la cobertura, que va en UTC.
        SELECT strftime(to_timestamp(t_wall_ns / 1000000000) AT TIME ZONE 'UTC',
                        '%Y-%m-%d %H') AS hora,
               count(*) AS n
        FROM ev WHERE event_type = 'token_launch'
        GROUP BY 1 ORDER BY 1
        """
    ).fetchall()

    migraciones = con.execute(
        "SELECT count(*) FROM ev WHERE event_type = 'token_migration'"
    ).fetchone()[0]

    # Coste medido, no supuesto: el screening son 3 llamadas por token (getAccountInfo,
    # getTokenLargestAccounts, getMultipleAccounts). El seguimiento del Sprint 3 va en lotes de
    # 100 (ADR-0001 punto 2), así que aporta ~0,07/token y deja de ser el gasto dominante.
    creditos_mes = por_dia * 3 * 30

    # Un día tiene ritmos muy distintos según la hora, así que el ritmo global esconde la
    # variación que más importa para dimensionar el presupuesto. Para el estimador robusto hace
    # falta saber qué horas están REALMENTE completas: con sesiones sueltas, la primera y la
    # última hora de cada sesión están a medias, y contarlas enteras hunde el ritmo.
    # Se cruza cada hora con los intervalos observados y sólo cuentan las que llegan a 45 min.
    cobertura: dict[str, float] = {}
    for a, b in intervalos:
        h = a - (a % NS_PER_HOUR)
        while h < b:
            solape = min(b, h + NS_PER_HOUR) - max(a, h)
            if solape > 0:
                clave = _hora_utc(h)
                cobertura[clave] = cobertura.get(clave, 0.0) + solape / NS_PER_MIN
            h += NS_PER_HOUR
    completas = [n for h, n in por_hora if cobertura.get(h, 0) >= 45]
    horas_cubiertas = len(cobertura)
    suficiente = observado_min >= 24 * 60
    # Mediana de horas completas × 24: no lo arrastra una sola hora punta, que es justo lo que
    # pide ADR-0009 al preferir estimadores robustos a momentos altos.
    por_dia_robusto = (sorted(completas)[len(completas) // 2] * 24) if completas else None

    return {
        "lanzamientos": total,
        "migraciones": migraciones,
        # Los dos números por separado a propósito: si difieren mucho, la captura tuvo cortes y
        # cualquier extrapolación sobre el span es basura.
        "observado_horas": round(observado_min / 60, 2),
        "span_calendario_horas": round(span_min / 60, 2),
        "captura_continua": bool(observado_min >= 0.95 * span_min),
        "lanzamientos_por_dia_extrapolado": round(por_dia, 1),
        "lanzamientos_por_dia_robusto": por_dia_robusto,
        "por_hora_completa": {
            "n": len(completas),
            "min": min(completas) if completas else None,
            "mediana": sorted(completas)[len(completas) // 2] if completas else None,
            "max": max(completas) if completas else None,
        },
        "por_hora": [{"hora": h, "n": n} for h, n in por_hora],
        "creditos_helius_mes_estimado": round(creditos_mes),
        "cabe_en_tier_gratuito": (
            bool(creditos_mes < 1_000_000)
            if suficiente
            else f"INDECIDIBLE: {horas_cubiertas} h observadas, hacen falta 24 "
            f"(proyeccion actual {creditos_mes:,.0f}/mes)"
        ),
    }


def section_socials(con) -> dict:
    """Cobertura de socials — cierra ADR-0012 con un dato en vez de una suposición."""
    if not _has(con, "socials_resolved", "socials_source"):
        return {"nota": "sin columnas de socials todavía"}
    # El desglose se hace sobre el estado FINAL, no sobre el del lanzamiento. Agrupar los
    # `token_launch` daba "resueltos: 0" para todo —correcto pero inútil, porque en t=0 nada está
    # resuelto por diseño (ADR-0012)— justo al lado de la línea que decía que había miles
    # resueltos. Una tabla que se contradice con su propio resumen es peor que no tenerla.
    rows = con.execute(
        """
        WITH meta AS (
            SELECT mint,
                   max(CASE WHEN socials_resolved THEN 1 ELSE 0 END) AS resuelto,
                   max(CASE WHEN telegram IS NOT NULL THEN 1 ELSE 0 END) AS tg
            FROM ev WHERE event_type = 'token_metadata' GROUP BY 1
        )
        SELECT CASE WHEN l.socials_resolved THEN 'payload'
                    WHEN m.resuelto = 1      THEN 'uri_fetch'
                    ELSE 'sin_resolver' END AS origen,
               count(*) AS n,
               sum(CASE WHEN l.socials_resolved OR m.resuelto = 1 THEN 1 ELSE 0 END) AS resueltos,
               sum(CASE WHEN l.telegram IS NOT NULL OR m.tg = 1 THEN 1 ELSE 0 END) AS con_telegram
        FROM ev l LEFT JOIN meta m USING (mint)
        WHERE l.event_type = 'token_launch'
        GROUP BY 1 ORDER BY 2 DESC
        """
    ).fetchall()
    total = sum(r[1] for r in rows)
    resueltos = sum(r[2] for r in rows if r[0] == "payload")  # sólo los que venían YA en el payload

    # Los resueltos por el fetcher llegan en un evento aparte, enlazado por mint.
    por_fetch = 0
    if _has(con, "event_type"):
        por_fetch = con.execute(
            "SELECT count(DISTINCT mint) FROM ev "
            "WHERE event_type = 'token_metadata' AND socials_resolved"
        ).fetchone()[0]

    return {
        "lanzamientos": total,
        "resueltos_en_payload": resueltos,
        "resueltos_por_fetch_uri": por_fetch,
        "cobertura_pct": round(100 * (resueltos + por_fetch) / total, 2) if total else 0.0,
        "por_origen": [
            {"origen": r[0], "n": r[1], "resueltos": r[2], "con_telegram": r[3]} for r in rows
        ],
        "veredicto_adr_0012": (
            "payload trae socials — Filtro 0 es gratis, §2.1 confirmado"
            if total and resueltos / total > 0.9
            else "hay que resolver el uri — Filtro 0 NO es gratis, ADR-0012 confirmado"
        ),
    }


def section_telegram_lift(con, min_obs_min: float) -> dict:
    """EL análisis obligatorio del sprint (§4 Sprint 1). El paper predice 8,94×."""
    if not _has(con, "telegram", "socials_resolved"):
        return {"nota": "sin datos de socials todavía"}

    max_ns = con.execute("SELECT max(t_wall_ns) FROM ev").fetchone()[0]
    if max_ns is None:
        return {"nota": "sin eventos"}
    corte_ns = max_ns - int(min_obs_min * NS_PER_MIN)

    # Socials efectivos: los del payload, o los que resolvió el fetcher para ese mint.
    # Los NO resueltos se excluyen: "no lo sabemos" no es "no tiene" (ADR-0012).
    row = con.execute(
        f"""
        WITH meta AS (
            SELECT mint,
                   max(CASE WHEN telegram IS NOT NULL THEN 1 ELSE 0 END) AS tg,
                   max(CASE WHEN socials_resolved THEN 1 ELSE 0 END)      AS resuelto
            FROM ev WHERE event_type = 'token_metadata' GROUP BY 1
        ),
        lanz AS (
            SELECT l.mint,
                   CASE WHEN l.socials_resolved THEN
                        CASE WHEN l.telegram IS NOT NULL THEN 1 ELSE 0 END
                   ELSE m.tg END AS tiene_telegram,
                   CASE WHEN l.socials_resolved OR m.resuelto = 1 THEN 1 ELSE 0 END AS resuelto
            FROM ev l LEFT JOIN meta m USING (mint)
            WHERE l.event_type = 'token_launch'
              AND l.mint IS NOT NULL
              AND l.t_wall_ns <= {corte_ns}
        ),
        grad AS (SELECT DISTINCT mint FROM ev WHERE event_type = 'token_migration')
        SELECT
            sum(CASE WHEN resuelto = 1 AND tiene_telegram = 1 THEN 1 ELSE 0 END),
            sum(CASE WHEN resuelto = 1 AND tiene_telegram = 1
                          AND l.mint IN (SELECT mint FROM grad) THEN 1 ELSE 0 END),
            sum(CASE WHEN resuelto = 1 AND tiene_telegram = 0 THEN 1 ELSE 0 END),
            sum(CASE WHEN resuelto = 1 AND tiene_telegram = 0
                          AND l.mint IN (SELECT mint FROM grad) THEN 1 ELSE 0 END),
            sum(CASE WHEN resuelto = 0 THEN 1 ELSE 0 END)
        FROM lanz l
        """
    ).fetchone()

    n_tg, g_tg, n_no, g_no, excl = (int(x or 0) for x in row)
    rr = risk_ratio_ci(g_tg, n_tg, g_no, n_no)
    out = {
        "ventana_censura_min": min_obs_min,
        "excluidos_sin_socials_resueltos": excl,
        "con_telegram": {
            "n": n_tg,
            "graduaron": g_tg,
            "tasa": round(g_tg / n_tg, 5) if n_tg else None,
            "ic95": [round(x, 5) for x in wilson_ci(g_tg, n_tg)] if n_tg else None,
        },
        "sin_telegram": {
            "n": n_no,
            "graduaron": g_no,
            "tasa": round(g_no / n_no, 5) if n_no else None,
            "ic95": [round(x, 5) for x in wilson_ci(g_no, n_no)] if n_no else None,
        },
    }
    if rr is None:
        out["lift"] = None
        out["veredicto"] = (
            "todavía sin graduaciones suficientes en algún grupo — "
            "sigue capturando, no concluyas nada"
        )
    else:
        v, lo, hi = rr
        out["lift"] = round(v, 3)
        out["lift_ic95"] = [round(lo, 3), round(hi, 3)]
        if lo > 1.0:
            compat = "compatible con 8,94×" if lo <= 8.94 <= hi else "INCOMPATIBLE con 8,94×"
            out["veredicto"] = f"lift significativo (IC excluye 1,0) — {compat}"
        else:
            out["veredicto"] = (
                "el IC incluye 1,0: aún no se distingue de 'sin efecto'. "
                "Más datos, o revisa el pipeline si ya hay volumen."
            )
    return out


def section_salud(con) -> dict:
    """Métrica de aceptación del sprint y salud de la captura."""
    out: dict = {}
    if _has(con, "gap_ms"):
        gaps = con.execute(
            "SELECT count(*), coalesce(max(gap_ms), 0), "
            "coalesce(sum(CASE WHEN gap_ms > 30000 THEN 1 ELSE 0 END), 0) "
            "FROM ev WHERE event_type = 'connection_gap'"
        ).fetchone()
        out["reconexiones"] = {
            "huecos": int(gaps[0]),
            "peor_hueco_s": round(gaps[1] / 1000, 2),
            "huecos_mayores_30s": int(gaps[2]),
        }

        # Hay DOS formas de perder datos y `connection_gap` sólo registra una. Si el proceso
        # muere —o lo reinicias— no se emite ningún evento: no hay nadie vivo para emitirlo.
        # Medido el 2026-08-24: 8 huecos de reconexión, el peor de 13 s, y el gate decía PASA
        # habiendo estado 72 h caído. La ausencia de eventos parecía salud perfecta.
        # El gate cuenta ahora ambas, porque para el dataset son lo mismo: tiempo sin escuchar.
        intervalos = sorted(
            (r[0], r[1])
            for r in con.execute(
                "SELECT min(t_wall_ns), max(t_wall_ns) FROM ev "
                "WHERE run_id IS NOT NULL GROUP BY run_id"
            ).fetchall()
            if r[0] is not None and r[1] is not None
        )
        caidas = [
            (intervalos[i][0] - intervalos[i - 1][1]) / 1e9 for i in range(1, len(intervalos))
        ]
        caidas_30 = [d for d in caidas if d > 30]
        out["proceso_caido"] = {
            "procesos_distintos": len(intervalos),
            "cortes": len(caidas),
            "cortes_mayores_30s": len(caidas_30),
            "peor_corte_h": round(max(caidas) / 3600, 2) if caidas else 0.0,
            "total_caido_h": round(sum(caidas) / 3600, 2),
        }
        total_30 = int(gaps[2]) + len(caidas_30)
        out["GATE_SPRINT_1"] = {
            "criterio": "cero huecos > 30 s en 7 dias, por reconexion O por proceso caido",
            "huecos_mayores_30s": total_30,
            "veredicto": "PASA" if total_30 == 0 else "FALLA",
        }
    if _has(con, "lag_p99_ms"):
        lag = con.execute(
            "SELECT coalesce(max(lag_p99_ms), 0), coalesce(max(lag_max_ms), 0) "
            "FROM ev WHERE event_type = 'loop_lag'"
        ).fetchone()
        out["event_loop"] = {
            "peor_p99_ms": round(lag[0], 2),
            "peor_lag_ms": round(lag[1], 2),
            "degradado": bool(lag[0] > 50),
        }
    if _has(con, "dropped_total"):
        d = con.execute(
            "SELECT coalesce(max(dropped_total), 0) FROM ev WHERE event_type = 'queue_drop'"
        ).fetchone()[0]
        out["eventos_descartados"] = int(d)
    if _has(con, "extraction_ok"):
        bad = con.execute(
            "SELECT count(*) FROM ev WHERE event_type = 'token_launch' AND NOT extraction_ok"
        ).fetchone()[0]
        out["extraccion_fallida"] = {
            "n": int(bad),
            "nota": "si es > 0, las claves del payload cambiaron. `raw` está intacto: rederiva.",
        }
    unparsed = con.execute(
        "SELECT count(*) FROM ev WHERE event_type = 'unparsed_message'"
    ).fetchone()[0]
    out["mensajes_no_clasificados"] = int(unparsed)
    return out


def _tiene_veredicto_final(con) -> bool:
    """¿Los eventos de metadata ya traen veredicto? Los datos viejos no lo tienen."""
    return bool(
        con.execute(
            "SELECT count(*) FROM ev "
            "WHERE event_type = 'token_metadata' AND metadata_decision IS NOT NULL"
        ).fetchone()[0]
    )


def section_rechazos(con) -> dict:
    """Tabla de motivos de rechazo (§4 Sprint 2 la exige; empezamos ya)."""
    if not _has(con, "metadata_decision"):
        return {}
    # El veredicto que cuenta es el del evento de metadata, no el del lanzamiento: en t=0 los
    # socials no existen y el filtro sólo puede decir UNKNOWN (ADR-0012). Leer los `token_launch`
    # daba "UNKNOWN: 100%, motivo socials_unresolved" — cierto y completamente vacío de contenido.
    fuente = "token_metadata" if _tiene_veredicto_final(con) else "token_launch"
    # `fuente` sale de la linea anterior y solo puede tomar dos valores literales; no hay
    # entrada externa en la consulta.
    rows = con.execute(
        f"SELECT metadata_decision, count(*) FROM ev "
        f"WHERE event_type = '{fuente}' AND metadata_decision IS NOT NULL "
        f"GROUP BY 1 ORDER BY 2 DESC"
    ).fetchall()
    motivos = con.execute(
        f"""
        SELECT motivo, count(*) AS n
        FROM (SELECT unnest(metadata_reasons) AS motivo FROM ev
              WHERE event_type = '{fuente}')
        GROUP BY 1 ORDER BY 2 DESC
        """
    ).fetchall()
    return {
        "fuente_del_veredicto": fuente,
        "nota": (
            "veredicto definitivo, tras resolver socials"
            if fuente == "token_metadata"
            else "PROVISIONAL: datos anteriores al veredicto final en token_metadata"
        ),
        "por_decision": {d: n for d, n in rows},
        "por_motivo": {m: n for m, n in motivos},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Análisis del Sprint 1")
    ap.add_argument("--raw-dir", default="data/raw")
    ap.add_argument("--parquet", action="store_true", help="Leer Parquet en vez de JSONL")
    ap.add_argument(
        "--min-observation-min",
        type=float,
        default=60.0,
        help="Excluye lanzamientos con menos de N min de seguimiento (censura por la derecha)",
    )
    ap.add_argument("--json", action="store_true", help="Salida JSON en vez de texto")
    args = ap.parse_args(argv)

    raw = Path(args.raw_dir)
    if not raw.exists() or not any(raw.glob("*.jsonl" if not args.parquet else "date=*")):
        print(f"No hay datos en {raw}. Arranca el listener primero.", file=sys.stderr)
        return 2

    con = connect(args.raw_dir, args.parquet)
    informe = {
        "1_volumen": section_volumen(con),
        "2_socials_adr_0012": section_socials(con),
        "3_lift_telegram": section_telegram_lift(con, args.min_observation_min),
        "4_salud_captura": section_salud(con),
        "5_rechazos": section_rechazos(con),
    }

    if args.json:
        print(json.dumps(informe, indent=2, ensure_ascii=False))
        return 0

    for titulo, datos in informe.items():
        print(f"\n{'=' * 78}\n{titulo.upper().replace('_', ' ')}\n{'=' * 78}")
        print(json.dumps(datos, indent=2, ensure_ascii=False))
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
