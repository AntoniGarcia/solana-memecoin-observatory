"""Estadística compartida por los scripts de análisis.

Vive en el paquete y no en `scripts/` porque la usan varios análisis y porque los intervalos de
confianza son parte del sistema, no un adorno del informe: los gates de §8.3 se evalúan sobre
ellos. Duplicar estas funciones sería duplicar el criterio de decisión.

Nota sobre lo que **no** hay aquí todavía: el bootstrap estacionario + BCa que exige
[ADR-0009](../../docs/adr/0009-gate-medibilidad-robusto.md). Llega en el Sprint 6, cuando haya
distribución de resultados por operación que remuestrear. Lo de ahora son proporciones y riesgos
relativos, que es lo que piden los Sprints 1-2.
"""

from __future__ import annotations

import math

Z95 = 1.959963984540054


def wilson_ci(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """IC de Wilson para una proporción.

    Se prefiere al intervalo normal porque aquí las tasas son bajas (la graduación ronda el 1-2%)
    y con `p` cercano a 0 el normal se sale del rango [0,1] y da coberturas malas. Wilson no.
    """
    if n <= 0:
        return (0.0, 0.0)
    p = successes / n
    d = 1 + z**2 / n
    centro = p + z**2 / (2 * n)
    medio = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))
    return (max(0.0, (centro - medio) / d), min(1.0, (centro + medio) / d))


def risk_ratio_ci(
    a: int, n1: int, c: int, n0: int, z: float = Z95
) -> tuple[float, float, float] | None:
    """Riesgo relativo e IC 95% por el método de Katz (normal sobre `log(RR)`).

    `a`/`n1` = éxitos/total del grupo expuesto; `c`/`n0` = del no expuesto.

    Devuelve `None` si algún grupo está vacío o sin éxitos: el logaritmo no existe y cualquier
    número que devolviéramos sería inventado. Un `None` explícito obliga a decir "todavía no se
    sabe", que es la respuesta correcta.
    """
    if n1 <= 0 or n0 <= 0 or a <= 0 or c <= 0:
        return None
    p1, p0 = a / n1, c / n0
    rr = p1 / p0
    se = math.sqrt(1 / a - 1 / n1 + 1 / c - 1 / n0)
    return (rr, rr * math.exp(-z * se), rr * math.exp(z * se))


def interpretar_lift(rr: tuple[float, float, float] | None, esperado: float | None = None) -> str:
    """Traduce un riesgo relativo a una frase honesta sobre lo que se puede concluir."""
    if rr is None:
        return "sin datos suficientes — no concluyas nada todavía"
    v, lo, hi = rr
    if lo > 1.0:
        base = f"efecto significativo ({v:.2f}×, IC {lo:.2f}-{hi:.2f}, excluye 1,0)"
        if esperado is not None:
            base += (
                f" — compatible con {esperado}×"
                if lo <= esperado <= hi
                else f" — INCOMPATIBLE con {esperado}×"
            )
        return base
    if hi < 1.0:
        return f"efecto significativo INVERSO ({v:.2f}×, IC {lo:.2f}-{hi:.2f})"
    return f"el IC incluye 1,0 ({v:.2f}×, IC {lo:.2f}-{hi:.2f}): no se distingue de 'sin efecto'"
