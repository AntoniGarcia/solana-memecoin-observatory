"""Esquema de eventos y derivación pura — implementa ADR-0007.

Reglas que gobiernan este módulo y que **no** se negocian:

1. **Todo es función pura.** Sin red, sin reloj, sin aleatoriedad. El instante de recepción
   entra como parámetro (`ClockReading`). Es lo que permite que el runner en vivo y el de
   replay compartan este código y produzcan bit a bit lo mismo.
2. **El payload crudo se guarda íntegro** en `raw`. Cualquier campo derivado se recomputa
   después; un campo crudo descartado se perdió para siempre. En ocho semanas el esquema va a
   evolucionar y vamos a querer recalcular features viejas sobre datos viejos.
3. **El esquema es sólo aditivo.** Se añaden campos, nunca se renombran ni se eliminan. Un
   cambio incompatible obliga a subir `SCHEMA_VERSION`.

Sobre la extracción de campos: la forma exacta del payload de PumpPortal no está verificada
desde aquí, así que la extracción es **defensiva** (varias claves candidatas) y el resultado
es reportable — `extraction_ok` dice si encontramos el `mint`. Si el día 1 los logs muestran
`extraction_ok=false`, sabemos en minutos que las claves cambiaron, y como `raw` está intacto
podemos recomputar todo el histórico sin recapturar nada.
"""

from __future__ import annotations

import json
from typing import Any

from .clock import ClockReading

# Sube SÓLO ante un cambio incompatible. Añadir campos no lo cambia (regla 3).
SCHEMA_VERSION = 1

# Identifica la versión de la lógica de derivación/decisión que produjo la fila.
# Sin esto no se puede saber qué código generó una decisión registrada hace un mes.
POLICY_VERSION = "metadata-v1"

# --- Tipos de evento ---------------------------------------------------------------------
# Los `noqa: S105` son falsos positivos: bandit ve "TOKEN" en el nombre y sospecha de un
# secreto. Son identificadores de tipo de evento.
EV_RUN_START = "run_start"
EV_TOKEN_LAUNCH = "token_launch"  # noqa: S105
EV_TOKEN_MIGRATION = "token_migration"  # noqa: S105
EV_TOKEN_METADATA = "token_metadata"  # noqa: S105
EV_CONNECTION_GAP = "connection_gap"
EV_QUEUE_DROP = "queue_drop"
EV_LOOP_LAG = "loop_lag"
EV_UNPARSED = "unparsed_message"
EV_TOKEN_SCREENING = "token_screening"  # noqa: S105
EV_TOKEN_PRICE = "token_price"  # noqa: S105

# --- Claves candidatas -------------------------------------------------------------------
_MINT_KEYS = ("mint", "mintAddress", "mint_address", "ca", "tokenAddress", "token")
_CREATOR_KEYS = ("traderPublicKey", "creator", "dev", "developer", "user", "owner")
_NAME_KEYS = ("name", "tokenName", "token_name")
_SYMBOL_KEYS = ("symbol", "ticker", "tokenSymbol")
_URI_KEYS = ("uri", "metadataUri", "metadata_uri", "tokenUri")
_SIGNATURE_KEYS = ("signature", "txSignature", "tx", "sig")
_POOL_KEYS = ("pool", "poolAddress", "market")

_TELEGRAM_KEYS = ("telegram", "telegramUrl", "tg")
_TWITTER_KEYS = ("twitter", "twitterUrl", "x", "xUrl")
_WEBSITE_KEYS = ("website", "websiteUrl", "web", "url", "homepage")

# Contenedores donde los socials pueden venir anidados.
_NESTED_CONTAINERS = ("metadata", "socials", "links", "extensions", "properties", "data")


def _first_present(obj: dict, keys: tuple) -> Any:
    """Primer valor no vacío entre varias claves candidatas."""
    for k in keys:
        v = obj.get(k)
        if v is not None and v != "":
            return v
    return None


def _clean_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def extract_socials(obj: dict) -> dict:
    """Extrae telegram / twitter / website de un payload o de un metadata JSON.

    Busca en el nivel superior y en los contenedores anidados habituales. **No** infiere
    socials escaneando URLs sueltas: un falso positivo aquí contamina el análisis obligatorio
    del Sprint 1, que es justamente el que mide el lift de Telegram (§4).
    """
    candidates: list[dict] = [obj]
    for c in _NESTED_CONTAINERS:
        nested = obj.get(c)
        if isinstance(nested, dict):
            candidates.append(nested)

    out: dict[str, str | None] = {"telegram": None, "twitter": None, "website": None}
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        out["telegram"] = out["telegram"] or _clean_str(_first_present(cand, _TELEGRAM_KEYS))
        out["twitter"] = out["twitter"] or _clean_str(_first_present(cand, _TWITTER_KEYS))
        out["website"] = out["website"] or _clean_str(_first_present(cand, _WEBSITE_KEYS))
    return out


def _base_event(
    event_type: str,
    clock: ClockReading,
    run_id: str,
    seq: int,
    source: str,
) -> dict:
    """Campos comunes a todo evento. El orden se mantiene estable para diffs legibles."""
    return {
        "schema_version": SCHEMA_VERSION,
        "policy_version": POLICY_VERSION,
        "run_id": run_id,
        "seq": seq,
        "source": source,
        "event_type": event_type,
        "t_mono_ns": clock.t_mono_ns,
        "t_wall_ns": clock.t_wall_ns,
        "clock_offset_ms": clock.clock_offset_ms,
    }


def build_launch_event(
    raw: dict,
    clock: ClockReading,
    run_id: str,
    seq: int,
    source: str = "pumpportal",
    slot: int | None = None,
) -> dict:
    """Evento de lanzamiento de token. FUNCIÓN PURA (ADR-0007).

    `socials_resolved` distingue tres estados y esa distinción importa:

    - ``True``  → sabemos con certeza qué socials tiene (venían en el payload).
    - ``False`` → hay un `uri` que aún no hemos resuelto (ADR-0012).

    Un token con socials sin resolver **no es** un token sin Telegram. Contarlo como tal
    sesgaría el análisis del Sprint 1 justo en la dirección que lo invalidaría.
    """
    mint = _clean_str(_first_present(raw, _MINT_KEYS))
    name = _clean_str(_first_present(raw, _NAME_KEYS))
    symbol = _clean_str(_first_present(raw, _SYMBOL_KEYS))
    uri = _clean_str(_first_present(raw, _URI_KEYS))
    socials = extract_socials(raw)
    # Sólo damos los socials por resueltos si el payload traía alguno; si no, queda pendiente
    # de resolver el `uri` en la etapa templada.
    resolved = any(socials.values())

    ev = _base_event(EV_TOKEN_LAUNCH, clock, run_id, seq, source)
    ev.update(
        {
            "slot": slot,
            "mint": mint,
            "creator": _clean_str(_first_present(raw, _CREATOR_KEYS)),
            "name": name,
            "symbol": symbol,
            "uri": uri,
            "signature": _clean_str(_first_present(raw, _SIGNATURE_KEYS)),
            "pool": _clean_str(_first_present(raw, _POOL_KEYS)),
            "telegram": socials["telegram"],
            "twitter": socials["twitter"],
            "website": socials["website"],
            "socials_resolved": resolved,
            "socials_source": "ws_payload" if resolved else "pending_uri",
            "name_len": len(name) if name else 0,
            "symbol_len": len(symbol) if symbol else 0,
            "extraction_ok": mint is not None,
            "raw": raw,
        }
    )
    return ev


def build_migration_event(
    raw: dict,
    clock: ClockReading,
    run_id: str,
    seq: int,
    source: str = "pumpportal",
    slot: int | None = None,
) -> dict:
    """Evento de migración (graduación). Es la ETIQUETA del Sprint 1: sin esto no hay análisis."""
    mint = _clean_str(_first_present(raw, _MINT_KEYS))
    ev = _base_event(EV_TOKEN_MIGRATION, clock, run_id, seq, source)
    ev.update(
        {
            "slot": slot,
            "mint": mint,
            "pool": _clean_str(_first_present(raw, _POOL_KEYS)),
            "signature": _clean_str(_first_present(raw, _SIGNATURE_KEYS)),
            "extraction_ok": mint is not None,
            "raw": raw,
        }
    )
    return ev


def build_metadata_event(
    mint: str,
    uri: str,
    metadata: dict,
    clock: ClockReading,
    run_id: str,
    seq: int,
    fetch_ms: float | None = None,
    error: str | None = None,
    source: str = "uri_fetch",
    name: str | None = None,
    symbol: str | None = None,
) -> dict:
    """Socials resueltos desde el `uri` del token (ADR-0012). Etapa templada, no camino crítico.

    Lleva **el veredicto definitivo del FILTRO 0**, no sólo los socials. El evento de lanzamiento
    sólo puede grabar un `UNKNOWN/socials_unresolved`, porque en ese instante los socials aún no
    existen; si el veredicto no se recalcula aquí, la decisión real del filtro **no queda escrita
    en ninguna parte** y la tabla de rechazos sólo sabe decir "pendiente" para todo.

    `name` y `symbol` hacen falta porque las reglas de longitud y de nombre vacío son parte del
    mismo veredicto: sin ellos, evaluar aquí marcaría todo como nombre vacío.
    """
    socials = (
        extract_socials(metadata)
        if metadata
        else {
            "telegram": None,
            "twitter": None,
            "website": None,
        }
    )
    ev = _base_event(EV_TOKEN_METADATA, clock, run_id, seq, source)
    ev.update(
        {
            "mint": mint,
            "uri": uri,
            "telegram": socials["telegram"],
            "twitter": socials["twitter"],
            "website": socials["website"],
            # Resuelto = la petición terminó bien, aunque no hubiera ningún social.
            # "sin Telegram" y "no lo sabemos" son hechos distintos.
            "socials_resolved": error is None,
            "fetch_ms": fetch_ms,
            "error": error,
            "raw": metadata,
            "name": name,
            "symbol": symbol,
        }
    )
    # Import local: `filters.metadata` no importa este módulo, pero dejarlo aquí mantiene la
    # dirección de dependencias evidente para quien lea el fichero.
    from .filters.metadata import evaluate as _evaluate_metadata

    ev.update(_evaluate_metadata(ev).to_dict())
    return ev


def build_screening_event(
    mint: str,
    screening: dict,
    clock: ClockReading,
    run_id: str,
    seq: int,
    inclusion_prob: float = 1.0,
    source: str = "onchain",
) -> dict:
    """Resultado del FILTRO 1 (ADR-0004). Etapa templada, enlazado al lanzamiento por `mint`.

    `screening_inclusion_prob` es obligatorio y no decorativo: con ~38.700 lanzamientos/día el
    presupuesto de créditos obliga a muestrear (ADR-0001), y sin la probabilidad de inclusión
    guardada **en la propia fila** no se puede reponderar sin sesgo después. Añadirla más tarde
    es imposible: la información de por qué entró cada token ya no existiría.
    """
    ev = _base_event(EV_TOKEN_SCREENING, clock, run_id, seq, source)
    ev.update(screening)
    ev["mint"] = mint
    ev["screening_inclusion_prob"] = inclusion_prob
    return ev


def build_price_event(
    mint: str,
    price: dict,
    clock: ClockReading,
    run_id: str,
    seq: int,
    source: str = "bonding_curve",
) -> dict:
    """Un checkpoint de precio del registro contrafactual (§4 Sprint 3).

    Una fila por (mint, checkpoint) en vez de una fila ancha por token con columnas
    `precio_1m ... precio_24h`. El almacenamiento es append-only: una fila ancha habria que
    MUTARLA siete veces segun van llegando los checkpoints, y eso rompe tanto la garantia de
    solo-anadir como el determinismo del replay de ADR-0007. La tabla ancha que pide el sprint
    se obtiene pivotando en el analisis, que es donde toca.
    """
    ev = _base_event(EV_TOKEN_PRICE, clock, run_id, seq, source)
    ev.update(price)
    ev["mint"] = mint
    return ev


def build_unparsed_event(
    payload: Any,
    clock: ClockReading,
    run_id: str,
    seq: int,
    reason: str,
    source: str = "pumpportal",
) -> dict:
    """Mensaje que no supimos clasificar. Se guarda igual: puede ser un cambio de su API."""
    ev = _base_event(EV_UNPARSED, clock, run_id, seq, source)
    ev.update(
        {"reason": reason, "raw": payload if isinstance(payload, dict) else {"text": str(payload)}}
    )
    return ev


def build_gap_event(
    clock: ClockReading,
    run_id: str,
    seq: int,
    disconnect_t_mono_ns: int,
    disconnect_t_wall_ns: int,
    gap_ms: float,
    attempt: int,
    reason: str,
    source: str = "pumpportal",
) -> dict:
    """Hueco de reconexión — fila de primera clase.

    La métrica de aceptación del Sprint 1 ("cero huecos >30 s") se calcula sobre esta tabla,
    no sobre impresiones ni sobre el log de texto.
    """
    ev = _base_event(EV_CONNECTION_GAP, clock, run_id, seq, source)
    ev.update(
        {
            "disconnect_t_mono_ns": disconnect_t_mono_ns,
            "disconnect_t_wall_ns": disconnect_t_wall_ns,
            "gap_ms": gap_ms,
            "attempt": attempt,
            "reason": reason,
        }
    )
    return ev


def build_queue_drop_event(
    clock: ClockReading,
    run_id: str,
    seq: int,
    queue_name: str,
    dropped_total: int,
    dropped_since_last: int,
) -> dict:
    """Eventos descartados por cola llena. Pérdida de datos: nunca puede desaparecer callada."""
    ev = _base_event(EV_QUEUE_DROP, clock, run_id, seq, "runtime")
    ev.update(
        {
            "queue_name": queue_name,
            "dropped_total": dropped_total,
            "dropped_since_last": dropped_since_last,
        }
    )
    return ev


def build_loop_lag_event(clock: ClockReading, run_id: str, seq: int, stats: dict) -> dict:
    """Lag del event loop. Es como detectamos una llamada bloqueante ANTES de que cueste dinero."""
    ev = _base_event(EV_LOOP_LAG, clock, run_id, seq, "runtime")
    ev.update(stats)
    return ev


def build_run_start_event(clock: ClockReading, run_id: str, seq: int, meta: dict) -> dict:
    """Marca de arranque: versión, configuración efectiva y entorno."""
    ev = _base_event(EV_RUN_START, clock, run_id, seq, "runtime")
    ev.update(meta)
    return ev


def to_json_line(event: dict) -> str:
    """Serialización canónica: claves ordenadas ⇒ bytes idénticos para eventos idénticos.

    Sin esto, el test de reproducibilidad bit a bit de ADR-0007 no se puede escribir.
    """
    return json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
