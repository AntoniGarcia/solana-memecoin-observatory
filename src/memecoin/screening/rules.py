"""Reglas duras v1 — evaluadas como HIPÓTESIS, no como filtro. Implementa ADR-0002.

§4 Sprint 2 lista las reglas (`mintAuthority is None`, `freezeAuthority is None`, top-10 < 30%,
sin extensiones Token-2022 peligrosas) apoyándose en el F1 96,46% de SolRugDetector. Pero ese F1
se midió sobre 100.063 tokens de **toda** Solana, donde esos campos varían porque los emisores son
distintos.
En pump.fun todos los tokens salen de la misma fábrica.

Por eso aquí **ninguna regla descarta nada todavía**. Se evalúan, se registran y se miden. El
`scripts/measure_rule_variance.py` dice después cuáles informan y cuáles son constantes. Una feature
con varianza ≈ 0 no discrimina por muy alto que sea su F1 en otra población.

Primera observación real (2026-08-21, n=1, o sea nada concluyente pero orientativo):

    mintAuthority: None · freezeAuthority: None
    programa: TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb  (Token-2022)
    extensiones: metadataPointer, tokenMetadata

Eso apunta justo a lo que teme ADR-0002. Y descubre un problema en la redacción de la regla de
extensiones: los tokens de pump.fun **siempre** llevan extensiones Token-2022. Una regla del tipo
"rechaza si tiene extensiones" rechazaría el 100%. Lo que importa es *qué* extensión, así que va por
lista de permitidas y no por ausencia.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Programas de token. pump.fun usa Token-2022, no el SPL Token clásico.
# Los `noqa: S105` son falsos positivos: bandit ve "TOKEN"/"PASS" en el nombre y sospecha de un
# secreto. Son direcciones de programa públicas y un veredicto del filtro.
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"  # noqa: S105
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"  # noqa: S105

# Extensiones observadas en tokens normales de pump.fun. Son inertes: apuntan a metadata.
BENIGN_EXTENSIONS = frozenset(
    {
        "metadataPointer",
        "tokenMetadata",
        "immutableOwner",
        "memoTransfer",
    }
)

# Extensiones que dan poder al creador sobre tus tokens DESPUÉS de que los compres. §7.2:
# "permanentDelegate permite al creador moverte los tokens directamente".
DANGEROUS_EXTENSIONS = frozenset(
    {
        "permanentDelegate",
        "transferFeeConfig",
        "transferHook",
        "nonTransferable",
        "defaultAccountState",
        "mintCloseAuthority",
        "confidentialTransferMint",
        "pausableConfig",
    }
)

# --- Motivos ------------------------------------------------------------------------------
R_MINT_AUTH = "mint_authority_activa"
R_FREEZE_AUTH = "freeze_authority_activa"
R_DANGEROUS_EXT = "extension_peligrosa"
R_UNKNOWN_EXT = "extension_desconocida"
R_CONCENTRATION = "concentracion_alta"
R_INSUFFICIENT_FLOAT = "float_insuficiente"
R_UNEXPECTED_PROGRAM = "programa_inesperado"

# Clasificación de cada regla (ADR-0002).
#   MEASURE = se mide su lift antes de dejarla decidir nada.
#   SANITY  = varianza ~0 confirmada; si dispara es señal de que cambió el protocolo, no
#             una decisión de trading.
# Todas empiezan en MEASURE a propósito: la promoción a SANITY la decide la medición, no yo.
MEASURE = "measure"
SANITY = "sanity"

RULE_CLASS: dict[str, str] = {
    R_MINT_AUTH: MEASURE,
    R_FREEZE_AUTH: MEASURE,
    R_DANGEROUS_EXT: MEASURE,
    R_UNKNOWN_EXT: MEASURE,
    R_CONCENTRATION: MEASURE,
    R_UNEXPECTED_PROGRAM: MEASURE,
}


@dataclass(frozen=True, slots=True)
class ConcentrationThresholds:
    """Umbrales de concentración (ADR-0003 revisado con datos reales).

    `min_float_pct` impide medir cuando la curva sigue prácticamente intacta.
    Cuando `top10_pct_total_supply` está disponible (estándar del sector), la concentración
    se contrasta contra el supply total (`max_top10_total_pct` y `max_top1_total_pct`) en vez
    de contra el float circulante, evitando el rechazo falso por saturación (`<=10` owners).
    """

    max_top10_pct: float = 0.30
    min_float_pct: float = 0.005  # 0,5% del supply circulando para que la métrica signifique algo
    top_n: int = 10
    max_top10_total_pct: float = 0.25
    max_top1_total_pct: float = 0.08


@dataclass(frozen=True, slots=True)
class RuleVerdict:
    """Resultado de evaluar las reglas. `decision` es informativa: en el Sprint 2 no descarta."""

    decision: str  # PASS / FAIL / UNKNOWN
    reasons: tuple[str, ...] = ()
    sanity_alerts: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "rules_decision": self.decision,
            "rules_reasons": list(self.reasons),
            "rules_sanity_alerts": list(self.sanity_alerts),
        }


DECISION_PASS = "PASS"  # noqa: S105
DECISION_FAIL = "FAIL"
DECISION_UNKNOWN = "UNKNOWN"


def classify_extensions(extensions: list[str]) -> tuple[list[str], list[str]]:
    """Separa extensiones en (peligrosas, desconocidas). Las benignas no se devuelven.

    Lista de permitidas, no de prohibidas: una extensión nueva que no conocemos se marca como
    desconocida y se revisa, en vez de colarse porque no estaba en una lista negra escrita antes
    de que existiera.
    """
    peligrosas = [e for e in extensions if e in DANGEROUS_EXTENSIONS]
    desconocidas = [
        e for e in extensions if e not in DANGEROUS_EXTENSIONS and e not in BENIGN_EXTENSIONS
    ]
    return peligrosas, desconocidas


def concentration_by_owner(
    accounts: list[dict],
    owners: dict[str, str],
    exclude_owners: set[str],
    top_n: int = 10,
) -> tuple[float | None, dict]:
    """Suma por **propietario**, no por token account, excluyendo curva y vaults.

    §2.2: `getTokenLargestAccounts` devuelve token accounts. Un mismo owner con varias ATAs aparece
    como entradas separadas, así que agrupar mal **subestima** la concentración real — el error va
    justo en la dirección que te haría aceptar un token concentrado.

    Devuelve `(cantidad_en_top_n, detalle)`. Las cantidades van en unidades base.
    """
    por_owner: dict[str, int] = {}
    excluido = 0
    sin_owner = 0
    for acc in accounts:
        addr = acc.get("address")
        cantidad = int(acc.get("amount") or 0)
        owner = owners.get(addr)
        if owner is None:
            sin_owner += cantidad
            continue
        if owner in exclude_owners:
            excluido += cantidad
            continue
        por_owner[owner] = por_owner.get(owner, 0) + cantidad

    ordenados = sorted(por_owner.values(), reverse=True)
    top = sum(ordenados[:top_n])
    return top, {
        "owners_distintos": len(por_owner),
        "excluido_curva_y_vaults": excluido,
        "sin_owner_resuelto": sin_owner,
        "top_n": top_n,
        "top1": ordenados[0] if ordenados else 0,
        # `getTokenLargestAccounts` sólo devuelve el top-20. Si hay 20 owners o menos, el "top-10"
        # es *todo lo que vemos* y la razón top_n/float sale 1,0 por construcción — medido el
        # 2026-08-24: 1,000 clavado en los 10 tokens medibles. Con esta marca el análisis puede
        # separar "concentrado" de "no había nada más que mirar", que no son lo mismo.
        "saturado": len(por_owner) <= top_n,
    }


def evaluate(screening: dict, thresholds: ConcentrationThresholds | None = None) -> RuleVerdict:
    """Evalúa las reglas sobre un resultado de screening. FUNCIÓN PURA.

    `decision` es descriptiva, no operativa: en el Sprint 2 nada se descarta por esto (ADR-0002).
    """
    th = thresholds or ConcentrationThresholds()
    reasons: list[str] = []
    alerts: list[str] = []

    def anota(motivo: str) -> None:
        if RULE_CLASS.get(motivo) == SANITY:
            # Varianza ~0 confirmada: que dispare significa que cambió algo en el protocolo.
            alerts.append(motivo)
        else:
            reasons.append(motivo)

    if screening.get("screening_ok") is False:
        return RuleVerdict(decision=DECISION_UNKNOWN, reasons=("screening_fallido",))

    if screening.get("mint_authority") is not None:
        anota(R_MINT_AUTH)
    if screening.get("freeze_authority") is not None:
        anota(R_FREEZE_AUTH)

    programa = screening.get("token_program")
    if programa not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM, None):
        anota(R_UNEXPECTED_PROGRAM)

    peligrosas, desconocidas = classify_extensions(screening.get("extensions") or [])
    if peligrosas:
        anota(R_DANGEROUS_EXT)
    if desconocidas:
        anota(R_UNKNOWN_EXT)

    # ADR-0003: la concentración sólo significa algo con float suficiente.
    top10_pct = screening.get("top10_pct_by_owner")
    top10_total = screening.get("top10_pct_total_supply")
    top1_total = screening.get("top1_pct_total_supply")
    if top10_pct is None and top10_total is None:
        reasons.append(R_INSUFFICIENT_FLOAT)
        decision = DECISION_UNKNOWN
    elif top10_total is not None:
        if top10_total > th.max_top10_total_pct or (
            top1_total is not None and top1_total > th.max_top1_total_pct
        ):
            anota(R_CONCENTRATION)
        decision = DECISION_FAIL if reasons else DECISION_PASS
    else:
        if top10_pct > th.max_top10_pct:
            anota(R_CONCENTRATION)
        decision = DECISION_FAIL if reasons else DECISION_PASS

    if reasons and decision != DECISION_UNKNOWN:
        decision = DECISION_FAIL

    return RuleVerdict(
        decision=decision,
        reasons=tuple(reasons),
        sanity_alerts=tuple(alerts),
    )


@dataclass
class FeatureStats:
    """Acumulador para medir varianza de una feature booleana (ADR-0002)."""

    name: str
    n: int = 0
    n_true: int = 0
    values: set = field(default_factory=set)

    def add(self, value) -> None:
        self.n += 1
        if isinstance(value, bool):
            self.n_true += int(value)
        if isinstance(value, (str, bool, int, type(None))):
            self.values.add(value)

    @property
    def minority_pct(self) -> float:
        """Porcentaje de la clase minoritaria. ~0 ⇒ la feature no aporta información."""
        if self.n == 0:
            return 0.0
        p = self.n_true / self.n
        return round(100 * min(p, 1 - p), 4)

    @property
    def is_constant(self) -> bool:
        return len(self.values) <= 1

    def verdict(self, umbral_pct: float = 1.0) -> str:
        if self.is_constant:
            return "CONSTANTE — degradar a asercion de sanidad (ADR-0002)"
        if self.minority_pct < umbral_pct:
            return f"casi constante ({self.minority_pct}%) — degradar a asercion de sanidad"
        return f"tiene varianza ({self.minority_pct}%) — medir su lift"
