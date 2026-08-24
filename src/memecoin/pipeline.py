"""Pipeline de derivación compartido por el runner en vivo y el de replay — ADR-0007.

Éste es el módulo que hace barato el Sprint 6. Toda la lógica que convierte un mensaje crudo en
una fila del dataset vive aquí y **en ningún otro sitio**. El runner en vivo lo alimenta desde el
WebSocket; el de replay, desde un fichero. Ni una línea duplicada, así que un backtest mide el
sistema real y no una reconstrucción hecha a mano cinco semanas después.

Restricción de pureza: nada aquí hace red, mira el reloj ni usa aleatoriedad. El instante de
recepción entra como parámetro. La única mutación es el contador `seq`, que es determinista dado
el mismo orden de entrada.
"""

from __future__ import annotations

from typing import Any

from .clock import ClockReading
from .events import (
    build_launch_event,
    build_migration_event,
    build_unparsed_event,
)
from .filters import metadata as metadata_filter

# --- Clasificación de mensajes -----------------------------------------------------------
# La forma exacta del protocolo de PumpPortal no está verificada desde aquí, así que la
# clasificación es defensiva y por capas: primero el campo explícito, después la forma del
# payload. Todo lo que no encaje se guarda igual como `unparsed_message` — puede ser un cambio
# de su API, y eso hay que verlo en los datos, no perderlo.

_CREATE_TYPES = {"create", "new", "newtoken", "new_token", "creation"}
_MIGRATE_TYPES = {"migrate", "migration", "migrated", "complete", "graduation"}
_TXTYPE_KEYS = ("txType", "tx_type", "type", "method", "event")

KIND_LAUNCH = "launch"
KIND_MIGRATION = "migration"
KIND_ACK = "ack"
KIND_UNKNOWN = "unknown"


def classify(payload: Any) -> tuple[str, str]:
    """Clasifica un payload. Devuelve `(kind, motivo)`; el motivo se registra para auditarlo."""
    if not isinstance(payload, dict):
        return KIND_UNKNOWN, "not_a_dict"

    # Acuse de suscripción: `{"message": "Successfully subscribed to ..."}`.
    if "message" in payload and not any(k in payload for k in ("mint", "txType")):
        return KIND_ACK, "subscription_ack"

    for key in _TXTYPE_KEYS:
        v = payload.get(key)
        if isinstance(v, str):
            norm = v.strip().lower().replace("-", "_")
            if norm in _CREATE_TYPES:
                return KIND_LAUNCH, f"{key}={v}"
            if norm in _MIGRATE_TYPES:
                return KIND_MIGRATION, f"{key}={v}"

    # Sin campo explícito: por la forma. Un lanzamiento trae metadata del token; una migración
    # trae mint y pool pero no `uri` ni `name`.
    has_mint = any(k in payload for k in ("mint", "mintAddress", "ca"))
    if has_mint:
        if any(k in payload for k in ("uri", "metadataUri", "name", "symbol")):
            return KIND_LAUNCH, "shape_has_metadata"
        if any(k in payload for k in ("pool", "poolAddress", "market")):
            return KIND_MIGRATION, "shape_has_pool"
        return KIND_UNKNOWN, "shape_mint_only"

    return KIND_UNKNOWN, "shape_unrecognized"


class Pipeline:
    """Convierte mensajes crudos en eventos derivados listos para escribir."""

    def __init__(
        self,
        run_id: str,
        thresholds: metadata_filter.MetadataThresholds | None = None,
        source: str = "pumpportal",
        start_seq: int = 0,
    ) -> None:
        self.run_id = run_id
        self.source = source
        self.thresholds = thresholds or metadata_filter.MetadataThresholds()
        self._seq = start_seq
        self.counts: dict[str, int] = {
            KIND_LAUNCH: 0,
            KIND_MIGRATION: 0,
            KIND_ACK: 0,
            KIND_UNKNOWN: 0,
            "extraction_failed": 0,
            "socials_pending": 0,
        }

    def next_seq(self) -> int:
        s = self._seq
        self._seq += 1
        return s

    @property
    def seq(self) -> int:
        return self._seq

    def process_message(self, payload: Any, clock: ClockReading) -> list[dict]:
        """Deriva los eventos de un mensaje crudo. Pura salvo por el contador `seq`.

        Devuelve una lista porque un mensaje puede producir cero o varios eventos, y así el
        llamante no necesita saber cuál es el caso.
        """
        kind, reason = classify(payload)
        self.counts[kind] = self.counts.get(kind, 0) + 1

        if kind == KIND_LAUNCH:
            ev = build_launch_event(
                raw=payload,
                clock=clock,
                run_id=self.run_id,
                seq=self.next_seq(),
                source=self.source,
            )
            ev = metadata_filter.apply(ev, self.thresholds)
            if not ev.get("extraction_ok"):
                # Señal de que las claves del payload cambiaron. `raw` está intacto, así que
                # es recuperable, pero hay que enterarse el día 1 y no en la semana 8.
                self.counts["extraction_failed"] += 1
            if ev.get("socials_source") == "pending_uri":
                self.counts["socials_pending"] += 1
            return [ev]

        if kind == KIND_MIGRATION:
            return [
                build_migration_event(
                    raw=payload,
                    clock=clock,
                    run_id=self.run_id,
                    seq=self.next_seq(),
                    source=self.source,
                )
            ]

        if kind == KIND_ACK:
            # Se registra igualmente: confirma que la suscripción se aceptó tras cada
            # reconexión, y eso es parte de la auditoría de huecos.
            return [
                build_unparsed_event(
                    payload=payload,
                    clock=clock,
                    run_id=self.run_id,
                    seq=self.next_seq(),
                    reason=reason,
                    source=self.source,
                )
            ]

        return [
            build_unparsed_event(
                payload=payload,
                clock=clock,
                run_id=self.run_id,
                seq=self.next_seq(),
                reason=reason,
                source=self.source,
            )
        ]

    def stats(self) -> dict:
        return {f"pipeline_{k}": v for k, v in self.counts.items()}
