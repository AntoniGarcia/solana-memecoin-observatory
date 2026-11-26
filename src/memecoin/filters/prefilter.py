"""ETAPA 0A — Prefiltro causal en t=0 (0 ms, 0 llamadas de red, 0 créditos RPC).

Filtra en memoria el ruido estructural medido sobre 189.120 lanzamientos reales:
- `is_mayhem_mode = true`: altera reservas virtuales iniciales y rompe la curva estándar de 30 SOL.
- Curvas no estándar (`vSolInBondingCurve < 29 SOL`).
- Dominios clonadores/autobots (`j7tracker`, `uxento`, `rapidlaunch`, etc.: ~30% flujo, <1.3% grad).
- Autocompra extrema o nula del creador (`solAmount = 0` o `> max_dev_sol`, autoliquidez).
- Creadores reincidentes fallidos (`>= max_failed_launches` previos con 0 grads: 41,7% del flujo).

Conserva además una memoria causal (`CreatorTracker`) persistible en SQLite fuera del event loop.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_BLOCKED_URI_HOSTS = (
    "metadata.j7tracker.io",
    "meta.uxento.io",
    "m.rapidlaunch.io",
    "md.sdfgsdfsdf.uk",
)

REASON_MAYHEM_MODE = "mayhem_mode"
REASON_NON_STANDARD_CURVE = "non_standard_curve"
REASON_CLONER_URI_HOST = "cloner_uri_host"
REASON_DEV_BUY_ZERO = "dev_buy_zero"
REASON_DEV_BUY_TOO_HIGH = "dev_buy_too_high"
REASON_SERIAL_FAILED_CREATOR = "serial_failed_creator"

DECISION_PASS = "PASS"  # noqa: S105
DECISION_REJECT = "REJECT"


@dataclass(frozen=True, slots=True)
class PrefilterThresholds:
    enabled: bool = True
    reject_mayhem_mode: bool = True
    min_initial_vsol: float = 29.0
    min_dev_sol: float = 0.01
    max_dev_sol: float = 4.0
    max_failed_launches: int = 3
    blocked_uri_hosts: tuple[str, ...] = DEFAULT_BLOCKED_URI_HOSTS


@dataclass(frozen=True, slots=True)
class PrefilterVerdict:
    decision: str
    reasons: tuple[str, ...]
    is_mayhem_mode: bool
    dev_sol_amount: float
    uri_host: str
    creator_prior_launches: int = 0
    creator_prior_graduations: int = 0
    proven_creator: bool = False

    def to_dict(self) -> dict:
        return {
            "prefilter_decision": self.decision,
            "prefilter_reasons": list(self.reasons),
            "is_mayhem_mode": self.is_mayhem_mode,
            "dev_sol_amount": round(self.dev_sol_amount, 6),
            "uri_host": self.uri_host,
            "creator_prior_launches": self.creator_prior_launches,
            "creator_prior_graduations": self.creator_prior_graduations,
            "proven_creator": self.proven_creator,
        }


def extract_uri_host(uri: str | None) -> str:
    if not uri:
        return ""
    s = uri.strip()
    if s.startswith("ipfs://"):
        return "ipfs_scheme"
    try:
        return (urlsplit(s).hostname or "").lower()
    except ValueError:
        return ""


def evaluate_launch(
    event: dict,
    thresholds: PrefilterThresholds | None = None,
    *,
    prior_launches: int = 0,
    prior_graduations: int = 0,
) -> PrefilterVerdict:
    """Evalúa un evento `token_launch` de forma pura y causal."""
    th = thresholds or PrefilterThresholds()
    raw = event.get("raw") if isinstance(event.get("raw"), dict) else {}
    is_mayhem = bool(raw.get("is_mayhem_mode") is True)

    try:
        dev_sol = float(raw.get("solAmount") or 0.0)
    except (TypeError, ValueError):
        dev_sol = 0.0

    vsol_raw = raw.get("vSolInBondingCurve")
    try:
        vsol = float(vsol_raw) if vsol_raw is not None else None
    except (TypeError, ValueError):
        vsol = None

    uri_host = extract_uri_host(event.get("uri") or raw.get("uri"))
    proven = prior_graduations >= 1 and (
        prior_launches == 0 or (prior_graduations / max(1, prior_launches)) >= 0.10
    )

    if not th.enabled:
        return PrefilterVerdict(
            decision=DECISION_PASS,
            reasons=(),
            is_mayhem_mode=is_mayhem,
            dev_sol_amount=dev_sol,
            uri_host=uri_host,
            creator_prior_launches=prior_launches,
            creator_prior_graduations=prior_graduations,
            proven_creator=proven,
        )

    reasons: list[str] = []
    if th.reject_mayhem_mode and is_mayhem:
        reasons.append(REASON_MAYHEM_MODE)
    if vsol is not None and vsol < th.min_initial_vsol:
        reasons.append(REASON_NON_STANDARD_CURVE)
    if uri_host and uri_host in th.blocked_uri_hosts and not proven:
        reasons.append(REASON_CLONER_URI_HOST)
    if dev_sol < th.min_dev_sol and not proven:
        reasons.append(REASON_DEV_BUY_ZERO)
    elif dev_sol > th.max_dev_sol:
        reasons.append(REASON_DEV_BUY_TOO_HIGH)
    if prior_launches >= th.max_failed_launches and prior_graduations == 0:
        reasons.append(REASON_SERIAL_FAILED_CREATOR)

    return PrefilterVerdict(
        decision=DECISION_REJECT if reasons else DECISION_PASS,
        reasons=tuple(reasons),
        is_mayhem_mode=is_mayhem,
        dev_sol_amount=dev_sol,
        uri_host=uri_host,
        creator_prior_launches=prior_launches,
        creator_prior_graduations=prior_graduations,
        proven_creator=proven,
    )


class CreatorTracker:
    """Memoria causal en RAM con respaldo opcional en SQLite.

    Las lecturas en el camino rápido ocurren en O(1) sobre un dict en memoria; la sincronización
    a SQLite se hace por lotes en un hilo secundario para no bloquear jamás el event loop.
    """

    def __init__(self, state_path: str | Path = "", mint_cache_size: int = 100_000) -> None:
        self._path = Path(state_path) if state_path else None
        self._stats: dict[str, list[int]] = {}  # creator -> [launches, graduations]
        self._mint_creator: OrderedDict[str, str] = OrderedDict()
        self._graduated_mints: set[str] = set()
        self._mint_cache_size = max(1000, mint_cache_size)
        self._dirty: set[str] = set()
        self._lock = threading.Lock()
        if self._path:
            self._load()

    def _load(self) -> None:
        assert self._path is not None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path, timeout=10)) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS creators (
                    creator TEXT PRIMARY KEY,
                    launches INTEGER NOT NULL DEFAULT 0,
                    graduations INTEGER NOT NULL DEFAULT 0
                )"""
            )
            for creator, launches, grads in db.execute(
                "SELECT creator, launches, graduations FROM creators"
            ):
                self._stats[creator] = [int(launches), int(grads)]

    def get_prior(self, creator: str | None) -> tuple[int, int]:
        if not creator:
            return 0, 0
        with self._lock:
            pair = self._stats.get(creator)
            return (pair[0], pair[1]) if pair else (0, 0)

    def record_launch(self, mint: str | None, creator: str | None) -> tuple[int, int]:
        """Devuelve `(prior_launches, prior_graduations)` ANTES de contabilizar este lanzamiento."""
        if not creator:
            return 0, 0
        with self._lock:
            pair = self._stats.get(creator)
            prior = (pair[0], pair[1]) if pair else (0, 0)
            if mint and mint in self._mint_creator:
                return prior
            if pair is None:
                self._stats[creator] = [1, 0]
            else:
                pair[0] += 1
            self._dirty.add(creator)
            if mint:
                self._mint_creator[mint] = creator
                if len(self._mint_creator) > self._mint_cache_size:
                    self._mint_creator.popitem(last=False)
            return prior

    def record_migration(self, mint: str | None) -> bool:
        if not mint:
            return False
        with self._lock:
            if mint in self._graduated_mints:
                return False
            creator = self._mint_creator.get(mint)
            if not creator:
                return False
            self._graduated_mints.add(mint)
            if len(self._graduated_mints) > self._mint_cache_size:
                self._graduated_mints.pop()
            pair = self._stats.setdefault(creator, [1, 0])
            pair[1] += 1
            self._dirty.add(creator)
            return True

    def flush(self) -> int:
        if not self._path:
            return 0
        with self._lock:
            if not self._dirty:
                return 0
            batch = [
                (c, self._stats[c][0], self._stats[c][1]) for c in self._dirty if c in self._stats
            ]
            self._dirty.clear()
        with closing(sqlite3.connect(self._path, timeout=10)) as db, db:
            db.executemany(
                """INSERT INTO creators(creator, launches, graduations) VALUES (?,?,?)
                ON CONFLICT(creator) DO UPDATE SET
                    launches=excluded.launches,
                    graduations=excluded.graduations""",
                batch,
            )
        return len(batch)
