#!/usr/bin/env python
"""¿Cuáles de las reglas duras informan de algo? — implementa ADR-0002.

§1.1 de ARQUITECTURA.md apoya toda la reorientación del sistema en el F1 96,46% de SolRugDetector.
Pero ese número se midió sobre 100.063 tokens de **toda** Solana, donde `mintAuthority` y
`freezeAuthority` varían porque los emisores son distintos. En pump.fun todos los tokens salen de la
misma fábrica, con la misma configuración.

Una feature con varianza ≈ 0 aporta ≈ 0 bits, por muy alto que sea su F1 en otra población. Y el
peligro no es que la regla falle: es que **parezca que funciona**. Un filtro que acepta el 100% da
métricas de aceptación impecables y cero poder discriminante, y eso sólo se ve mirando la varianza.

Este script mira la varianza. Para cada feature:

  1. ¿Es constante en NUESTRA población? ⇒ degradar a aserción de sanidad.
  2. ¿Clase minoritaria < umbral? ⇒ degradar igual, es casi constante.
  3. ¿Tiene varianza? ⇒ medir su lift contra la graduación, con intervalo de confianza.

Uso:
    python scripts/measure_rule_variance.py --raw-dir data/raw
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from memecoin.replay.source import iter_jsonl_dir
from memecoin.screening import rules as R
from memecoin.stats import interpretar_lift, risk_ratio_ci, wilson_ci

# Features booleanas derivadas del screening. La clave es el nombre; el valor, cómo extraerla.
FEATURES = {
    "mint_authority_activa": lambda s: s.get("mint_authority") is not None,
    "freeze_authority_activa": lambda s: s.get("freeze_authority") is not None,
    "es_token_2022": lambda s: bool(s.get("is_token_2022")),
    "tiene_extension_peligrosa": lambda s: bool(
        R.classify_extensions(s.get("extensions") or [])[0]
    ),
    "tiene_extension_desconocida": lambda s: bool(
        R.classify_extensions(s.get("extensions") or [])[1]
    ),
    "concentracion_medible": lambda s: s.get("top10_pct_by_owner") is not None,
    "concentracion_alta": lambda s: (s.get("top10_pct_by_owner") or 0) > 0.30,
    # `concentracion_alta` se satura: el top-20 que devuelve el nodo son TODOS los tenedores de un
    # token recién nacido, así que la razón sale 1,0 por construcción (medido: 10 de 10). Estas dos
    # son las que conservan varianza y merecen que se les mida el lift.
    "top1_mayoritario": lambda s: (s.get("top1_pct_by_owner") or 0) > 0.50,
    "pocos_owners": lambda s: (s.get("conc_owners_distintos") or 0) <= 5,
}


def cargar(raw_dir: str) -> tuple[dict, set]:
    """Devuelve (screenings por mint, mints que graduaron)."""
    screenings: dict[str, dict] = {}
    graduados: set[str] = set()
    for ev in iter_jsonl_dir(raw_dir):
        tipo = ev.get("event_type")
        mint = ev.get("mint")
        if not mint:
            continue
        if tipo == "token_screening":
            screenings[mint] = ev
        elif tipo == "token_migration":
            graduados.add(mint)
    return screenings, graduados


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Varianza y lift de las reglas duras (ADR-0002)")
    ap.add_argument("--raw-dir", default="data/raw")
    ap.add_argument(
        "--umbral-pct",
        type=float,
        default=1.0,
        help="Clase minoritaria por debajo de esto ⇒ degradar a aserción de sanidad",
    )
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    screenings, graduados = cargar(args.raw_dir)

    if not screenings:
        print(
            "No hay eventos `token_screening` todavía.\n\n"
            "El FILTRO 1 necesita un RPC que sirva `getTokenLargestAccounts`. El endpoint público\n"
            "de Solana lo bloquea con 429 sistemáticamente (comprobado a 1,5 RPS con 10 s de\n"
            "backoff: no es cuestión de caudal, sencillamente no lo sirve).\n\n"
            "Consigue una API key gratuita de Helius y arranca con:\n"
            "  MEMECOIN__RPC__URL='https://mainnet.helius-rpc.com/?api-key=TU_KEY'\n",
            file=sys.stderr,
        )
        return 2

    stats = {nombre: R.FeatureStats(nombre) for nombre in FEATURES}
    tabla: dict[str, dict[bool, list[bool]]] = defaultdict(lambda: {True: [], False: []})

    ok = 0
    for mint, ev in screenings.items():
        if not ev.get("screening_ok"):
            continue
        ok += 1
        graduo = mint in graduados
        for nombre, extraer in FEATURES.items():
            try:
                valor = bool(extraer(ev))
            except Exception:
                continue
            stats[nombre].add(valor)
            tabla[nombre][valor].append(graduo)

    informe: dict = {
        "screenings_totales": len(screenings),
        "screenings_ok": ok,
        "graduaciones_observadas": len(graduados & set(screenings)),
        "features": {},
    }

    for nombre, st in stats.items():
        entrada: dict = {
            "n": st.n,
            "clase_minoritaria_pct": st.minority_pct,
            "constante": st.is_constant,
            "veredicto_adr_0002": st.verdict(args.umbral_pct),
        }
        expuestos = tabla[nombre][True]
        no_expuestos = tabla[nombre][False]
        if expuestos and no_expuestos:
            a, n1 = sum(expuestos), len(expuestos)
            c, n0 = sum(no_expuestos), len(no_expuestos)
            entrada["con_feature"] = {
                "n": n1,
                "graduaron": a,
                "ic95_tasa": [round(x, 5) for x in wilson_ci(a, n1)],
            }
            entrada["sin_feature"] = {
                "n": n0,
                "graduaron": c,
                "ic95_tasa": [round(x, 5) for x in wilson_ci(c, n0)],
            }
            rr = risk_ratio_ci(a, n1, c, n0)
            entrada["lift"] = None if rr is None else round(rr[0], 3)
            entrada["lift_ic95"] = None if rr is None else [round(rr[1], 3), round(rr[2], 3)]
            entrada["interpretacion"] = interpretar_lift(rr)
        else:
            entrada["interpretacion"] = (
                "sin ambos grupos: no hay contraste posible — es la definición de constante"
            )
        informe["features"][nombre] = entrada

    if args.json:
        print(json.dumps(informe, indent=2, ensure_ascii=False))
        return 0

    print("=" * 82)
    print("VARIANZA Y LIFT DE LAS REGLAS DURAS (ADR-0002)")
    print("=" * 82)
    print(
        f"screenings ok: {ok}/{len(screenings)} | "
        f"graduaciones entre ellos: {informe['graduaciones_observadas']}"
    )
    print()
    print(f"{'feature':32} {'n':>6} {'minor%':>8}  veredicto")
    print("-" * 82)
    for nombre, e in informe["features"].items():
        print(f"{nombre:32} {e['n']:>6} {e['clase_minoritaria_pct']:>8}  {e['veredicto_adr_0002']}")
    print()
    print("LIFT CONTRA GRADUACIÓN (sólo las que tienen varianza)")
    print("-" * 82)
    hay = False
    for nombre, e in informe["features"].items():
        if e.get("lift") is not None or "con_feature" in e:
            hay = True
            print(f"  {nombre}: {e.get('interpretacion')}")
    if not hay:
        print("  ninguna feature tiene varianza suficiente para medir lift.")
        print("  Si esto se mantiene con volumen, ADR-0002 queda confirmado: las reglas duras")
        print("  heredadas de SolRugDetector no discriminan dentro del universo pump.fun.")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
