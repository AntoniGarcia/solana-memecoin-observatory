"""FILTRO 0 — metadata. Etapa A del pipeline: sin red, sin estado, función pura.

Corresponde al primer bloque del plano rápido de ARQUITECTURA.md §2.1. Ahí se le atribuye el
descarte de la mayoría de candidatos apoyándose en la señal de Telegram (HR 5,40, graduación
8,94×, §1.2).

**En el Sprint 1 este filtro NO descarta nada.** Registra su veredicto y deja pasar todo. Hay
dos razones y las dos son deliberadas:

1. El registro contrafactual (§4 Sprint 3) necesita el resultado de los tokens **rechazados**.
   Un filtro que descarta en el sprint del oído destruye el grupo de comparación antes de que
   exista, y con él el brazo de control de ADR-0010.
2. El umbral correcto todavía no se conoce: se deriva de los datos que este sprint recoge, no
   al revés. Fijarlo ahora sería elegir a ojo el parámetro que el proyecto existe para medir.

`decision` se registra; la acción sobre esa decisión llega en el Sprint 5.
"""

from __future__ import annotations

from dataclasses import dataclass

# Motivos de rechazo. §4 Sprint 2 exige registrar el motivo EXACTO de cada rechazo; empezamos
# con esa disciplina desde el Sprint 1 para que la tabla de rechazos sea homogénea.
REASON_NO_TELEGRAM = "no_telegram"
REASON_NO_SOCIALS_AT_ALL = "no_socials_at_all"
REASON_SOCIALS_UNRESOLVED = "socials_unresolved"
REASON_NO_MINT = "no_mint"
REASON_NAME_TOO_LONG = "name_too_long"
REASON_SYMBOL_TOO_LONG = "symbol_too_long"
REASON_EMPTY_NAME = "empty_name"

DECISION_PASS = "PASS"  # noqa: S105 - veredicto del filtro, no una contraseña
DECISION_REJECT = "REJECT"
DECISION_UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class MetadataThresholds:
    """Umbrales del filtro. Provisionales por definición: se calibran con los datos del sprint."""

    require_telegram: bool = True
    max_name_len: int = 64
    max_symbol_len: int = 16
    require_nonempty_name: bool = True


@dataclass(frozen=True, slots=True)
class MetadataVerdict:
    decision: str
    reasons: tuple[str, ...]
    has_telegram: bool | None
    has_twitter: bool | None
    has_website: bool | None

    def to_dict(self) -> dict:
        return {
            "metadata_decision": self.decision,
            "metadata_reasons": list(self.reasons),
            "has_telegram": self.has_telegram,
            "has_twitter": self.has_twitter,
            "has_website": self.has_website,
        }


def evaluate(event: dict, thresholds: MetadataThresholds | None = None) -> MetadataVerdict:
    """Evalúa un evento de lanzamiento ya derivado. Pura: mismo input ⇒ mismo output.

    Devuelve `DECISION_UNKNOWN` cuando los socials no están resueltos (ADR-0012). Eso **no** es
    lo mismo que rechazar: significa que todavía no hay información suficiente para decidir, y
    mezclar ambos casos sesgaría el análisis del lift de Telegram del Sprint 1.
    """
    th = thresholds or MetadataThresholds()
    reasons: list[str] = []

    if not event.get("mint"):
        reasons.append(REASON_NO_MINT)

    name = event.get("name") or ""
    symbol = event.get("symbol") or ""
    if th.require_nonempty_name and not name.strip():
        reasons.append(REASON_EMPTY_NAME)
    if len(name) > th.max_name_len:
        reasons.append(REASON_NAME_TOO_LONG)
    if len(symbol) > th.max_symbol_len:
        reasons.append(REASON_SYMBOL_TOO_LONG)

    resolved = bool(event.get("socials_resolved"))
    if not resolved:
        # Tres estados, no dos: "no lo sabemos" no es "no tiene" (ADR-0012).
        reasons.append(REASON_SOCIALS_UNRESOLVED)
        return MetadataVerdict(
            decision=DECISION_UNKNOWN,
            reasons=tuple(reasons),
            has_telegram=None,
            has_twitter=None,
            has_website=None,
        )

    has_telegram = bool(event.get("telegram"))
    has_twitter = bool(event.get("twitter"))
    has_website = bool(event.get("website"))

    if th.require_telegram and not has_telegram:
        reasons.append(REASON_NO_TELEGRAM)
    if not (has_telegram or has_twitter or has_website):
        reasons.append(REASON_NO_SOCIALS_AT_ALL)

    return MetadataVerdict(
        decision=DECISION_REJECT if reasons else DECISION_PASS,
        reasons=tuple(reasons),
        has_telegram=has_telegram,
        has_twitter=has_twitter,
        has_website=has_website,
    )


def apply(event: dict, thresholds: MetadataThresholds | None = None) -> dict:
    """Devuelve una **copia** del evento con el veredicto incorporado.

    Copia y no mutación: la pureza de ADR-0007 exige que reprocesar el mismo evento dé lo mismo,
    y eso se rompe en cuanto una función modifica su entrada.
    """
    enriched = dict(event)
    enriched.update(evaluate(event, thresholds).to_dict())
    return enriched
