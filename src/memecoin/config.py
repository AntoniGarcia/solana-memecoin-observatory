"""Carga de configuración: TOML + overrides por variable de entorno.

Se usa `tomllib` de stdlib a propósito (ADR-0011): una dependencia menos en el árbol es una
superficie de ataque menos, y aquí no necesitamos nada que stdlib no dé.

Regla de secretos (ARQUITECTURA.md §7.1): los secretos **sólo** entran por entorno, nunca por
el fichero TOML, que sí se versiona. Si un secreto acaba en `config/default.toml`, acaba en git.

Override por entorno: ``MEMECOIN__<SECCION>__<CLAVE>``, p. ej. ``MEMECOIN__PUMPPORTAL__URL``
o ``MEMECOIN__WATCHDOG__ALERT_P99_MS``.

Nota: este módulo **no** usa ``from __future__ import annotations`` a propósito. Necesitamos
que ``dataclasses.fields()`` devuelva tipos reales y no cadenas para poder convertir los
valores de entorno, que siempre llegan como ``str``.
"""

import os
import tomllib
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any, Union

ENV_PREFIX = "MEMECOIN"
ENV_SEP = "__"


def load_env_file(path: str) -> None:
    """Carga explícita de MEMECOIN__; no ejecuta shell ni sustituye el entorno existente."""
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key.startswith("MEMECOIN__"):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


@dataclass(frozen=True, slots=True)
class PumpPortalConfig:
    """Cliente WebSocket de ingesta.

    `url` y `subscriptions` son configurables a propósito: la forma exacta del protocolo de
    PumpPortal no está fijada en nuestro código, así que un cambio de su API es un cambio de
    configuración y no un despliegue.
    """

    url: str = "wss://pumpportal.fun/api/data"
    # subscribeMigration es obligatorio, no opcional: sin migraciones no hay etiqueta de
    # graduación y el análisis obligatorio del Sprint 1 (§4) no se puede responder.
    subscriptions: tuple = ("subscribeNewToken", "subscribeMigration")
    ping_interval_s: float = 20.0
    ping_timeout_s: float = 20.0
    # Detector de socket medio-abierto a nivel de aplicación: si no llega NINGÚN mensaje en
    # este tiempo se fuerza la reconexión, aunque el TCP parezca vivo. Es la causa nº1 de
    # huecos de datos silenciosos y el ping de protocolo no siempre la detecta.
    stale_timeout_s: float = 90.0
    open_timeout_s: float = 20.0
    # Backoff exponencial con jitter completo. UNA SOLA CONEXIÓN (§4 Sprint 1: abrir varias
    # gana un ban de una hora), así que reconectar mal es caro.
    backoff_initial_s: float = 1.0
    backoff_max_s: float = 60.0
    backoff_factor: float = 2.0
    max_message_bytes: int = 1_048_576


@dataclass(frozen=True, slots=True)
class QueueConfig:
    """Cola acotada entre ingesta y procesamiento (§2.2: drop-oldest)."""

    maxsize: int = 10_000


@dataclass(frozen=True, slots=True)
class StorageConfig:
    raw_dir: str = "data/raw"
    parquet_dir: str = "data/parquet"
    # Cola del escritor. Si se llena se descarta y se cuenta: perder un evento es malo,
    # bloquear el event loop es peor (§2.1).
    writer_queue_maxsize: int = 50_000
    # fsync por lote. 0 = sin fsync explícito (más rápido; se confía en el SO).
    fsync_every_n: int = 0


@dataclass(frozen=True, slots=True)
class ClockConfig:
    """ADR-0006: monotonic para intervalos, wall calibrado para comparar con la cadena."""

    ntp_server: str = "pool.ntp.org"
    ntp_sync_interval_s: float = 300.0
    ntp_timeout_s: float = 5.0


@dataclass(frozen=True, slots=True)
class WatchdogConfig:
    """Monitor de lag del event loop.

    Un `await` que tarda más de lo que debería es la forma en que un presupuesto de latencia se
    evapora sin que nada falle. Sin esta medición, no te enteras.
    """

    interval_ms: float = 100.0
    alert_p99_ms: float = 50.0
    report_interval_s: float = 300.0
    window: int = 6_000


@dataclass(frozen=True, slots=True)
class MetadataFetchConfig:
    """Resolución de socials desde el `uri` del token (ADR-0012).

    Etapa TEMPLADA, nunca dentro del event loop: hace red. Ver ADR-0004.
    """

    enabled: bool = True
    gateways: tuple = ("https://ipfs.filebase.io/ipfs/",)
    concurrency: int = 4
    rate_limit_rps: float = 1.0
    timeout_s: float = 8.0
    max_bytes: int = 262_144
    queue_maxsize: int = 5_000

    sample_rate: float = 1.0
    sample_seed: str = "sprint2"
    max_age_s: float = 180.0

    def __post_init__(self):
        if not 0 <= self.sample_rate <= 1 or not 1 <= self.max_age_s <= 3600:
            raise ValueError("metadata: muestra entre 0 y 1 y edad entre 1 y 3600 s")
        if min(self.concurrency, self.queue_maxsize, self.max_bytes) < 1:
            raise ValueError("metadata: límites positivos obligatorios")


@dataclass(frozen=True, slots=True)
class RpcConfig:
    """Cliente RPC de Solana. Etapa templada (ADR-0004)."""

    # Por defecto el endpoint publico, que es keyless y sirve para desarrollo. Devuelve 429 en
    # `getTokenLargestAccounts` casi a la primera (comprobado 2026-08-21), asi que para volumen
    # real hace falta Helius: MEMECOIN__RPC__URL con la key va por entorno, nunca aqui.
    url: str = "https://api.mainnet-beta.solana.com"
    # Helius Free son 10 RPS. Se deja margen: apurar la cuota es como se gana un 429.
    rate_rps: float = 8.0
    timeout_s: float = 15.0
    max_retries: int = 2
    commitment: str = "confirmed"
    # ADR-0001: techo mensual explicito. Rechaza antes de gastar en vez de descubrirlo por factura.
    monthly_credit_limit: int = 1_000_000
    credit_reserve_pct: float = 0.05
    credit_state_path: str = "data/state/rpc_credits.sqlite3"
    wallet_monthly_credit_limit: int = 100_000
    wallet_daily_credit_limit: int = 3_000


@dataclass(frozen=True, slots=True)
class WalletConfig:
    """Investigación por RPC estándar; sin feed de trades de pago ni firma."""

    state_path: str = "data/wallets/research.sqlite3"
    max_wallets: int = 20
    poll_interval_s: float = 900.0
    history_days: int = 30
    page_size: int = 100
    pages_per_cycle: int = 2
    transactions_per_cycle: int = 100
    max_attempts: int = 5

    def __post_init__(self) -> None:
        if not 1 <= self.max_wallets <= 20:
            raise ValueError("wallets.max_wallets debe estar entre 1 y 20")
        if self.poll_interval_s < 60 or not 1 <= self.history_days <= 90:
            raise ValueError("wallets: intervalo >= 60 s e historial entre 1 y 90 días")
        if not 1 <= self.page_size <= 1000:
            raise ValueError("wallets.page_size debe estar entre 1 y 1000")
        if min(self.pages_per_cycle, self.transactions_per_cycle, self.max_attempts) < 1:
            raise ValueError("wallets: límites de trabajo deben ser positivos")


@dataclass(frozen=True, slots=True)
class PrefilterConfig:
    """ETAPA 0A: prefiltro causal en t=0 (memoria, 0 créditos RPC)."""

    enabled: bool = True
    state_path: str = ""
    reject_mayhem_mode: bool = True
    min_initial_vsol: float = 29.0
    min_dev_sol: float = 0.01
    max_dev_sol: float = 4.0
    max_failed_launches: int = 3
    blocked_uri_hosts: tuple = (
        "metadata.j7tracker.io",
        "meta.uxento.io",
        "m.rapidlaunch.io",
        "md.sdfgsdfsdf.uk",
    )
    priority_metadata: bool = False


@dataclass(frozen=True, slots=True)
class ScreeningConfig:
    """FILTRO 1 on-chain. Pool acotado detras de la cuota (ADR-0004)."""

    enabled: bool = True
    concurrency: int = 4
    queue_maxsize: int = 5_000
    cache_size: int = 20_000
    # ADR-0001 punto 4: con ~38.700 lanzamientos/dia el presupuesto no da para todos. El muestreo
    # es DETERMINISTA por hash del mint, para que el replay reproduzca exactamente que tokens se
    # analizaron (ADR-0007) y el brazo de control sea reproducible (ADR-0010).
    sample_rate: float = 1.0
    sample_seed: str = "sprint2"
    # Espera antes de consultar el nodo. NO es un ajuste de cortesia: medido el 2026-08-24, el
    # WebSocket entrega el lanzamiento ANTES de que el nodo RPC tenga la cuenta en `confirmed`, y
    # preguntar a t=0 devuelve "mint no encontrado" o "not a Token mint" para un mint que existe.
    # Coincide con el instante que pide ADR-0003 para la concentracion, asi que el mismo retraso
    # arregla la carrera y hace medible el float. Se registra el tiempo real esperado en cada fila
    # para poder recalibrarlo con datos en vez de por intuicion.
    delay_s: float = 30.0
    priority_delay_s: float = 12.0
    # ADR-0003: sin este float minimo, la concentracion es ruido de que transaccion entro primero.
    max_top10_pct: float = 0.30
    max_top10_total_pct: float = 0.25
    max_top1_total_pct: float = 0.08
    min_float_pct: float = 0.005
    top_n: int = 10


@dataclass(frozen=True, slots=True)
class TrackingConfig:
    """Registro contrafactual del Sprint 3: precios por checkpoint, en lote."""

    enabled: bool = False
    # §4 Sprint 3: 1, 5, 15, 30 min, 1 h, 6 h, 24 h. En minutos.
    checkpoints_min: tuple[float, ...] = (1, 5, 15, 30, 60, 360, 1440)
    # Cada cuanto se despierta el planificador. Mas alto = lotes mas llenos (mas barato) pero
    # checkpoints menos precisos. La precision real de cada fila se guarda en `edad_real_s`.
    tick_s: float = 5.0
    # Tope de checkpoints pendientes en memoria. Con el de 24 h un token ocupa sitio un dia
    # entero; sin tope, una rafaga sostenida acabaria comiendose la RAM.
    max_pending: int = 500_000
    pending_state_path: str = ""
    resume_max_lateness_s: float = 120.0
    fast_checkpoints_min: tuple[float, ...] = (0.25, 0.5, 2, 3, 10)

    @staticmethod
    def _format_checkpoints(values: tuple[float, ...]) -> list[tuple[str, float]]:
        salida = []
        for m in values:
            if 0 < m < 1:
                etiqueta = f"t{round(m * 60)}s"
            elif m < 60:
                etiqueta = f"t{int(m)}m"
            elif m < 1440:
                etiqueta = f"t{int(m / 60)}h"
            else:
                etiqueta = f"t{int(m / 1440)}d"
            salida.append((etiqueta, float(m)))
        return salida

    def checkpoints(self) -> list[tuple[str, float]]:
        """Devuelve (etiqueta, minutos). La etiqueta es la que veran las columnas del registro."""
        return self._format_checkpoints(self.checkpoints_min)

    def fast_checkpoints(self) -> list[tuple[str, float]]:
        """Checkpoints tempranos e intraposición para candidatos prioritarios."""
        base = {lbl for lbl, _ in self.checkpoints()}
        return [
            (lbl, m)
            for lbl, m in self._format_checkpoints(self.fast_checkpoints_min)
            if lbl not in base
        ]


@dataclass(frozen=True, slots=True)
class HealthConfig:
    """Dead-man's switch y alertas (§3, §7.6). Todos los campos son secretos: sólo por entorno."""

    healthchecks_url: str = ""
    heartbeat_interval_s: float = 300.0
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_enabled: bool = False
    request_timeout_s: float = 10.0


@dataclass(frozen=True, slots=True)
class NewsConfig:
    state_path: str = "data/news/observations.sqlite3"
    poll_interval_s: float = 600.0
    daily_request_limit: int = 1000
    monthly_request_limit: int = 25000
    market_tokens_per_cycle: int = 4
    max_response_bytes: int = 2_000_000
    enabled_sources: tuple = ("coindesk", "solana_official", "dex_boosts")

    def __post_init__(self):
        if self.poll_interval_s < 300 or not 0 <= self.market_tokens_per_cycle <= 20:
            raise ValueError("news: intervalo >=300 s y máximo 20 tokens por ciclo")
        if min(self.daily_request_limit, self.monthly_request_limit) < 1:
            raise ValueError("news: cuotas positivas obligatorias")
        if not 1024 <= self.max_response_bytes <= 5_000_000:
            raise ValueError("news: tamaño máximo fuera de rango")


@dataclass(frozen=True, slots=True)
class AppConfig:
    env: str = "dev"
    log_level: str = "INFO"
    pumpportal: PumpPortalConfig = PumpPortalConfig()
    queue: QueueConfig = QueueConfig()
    storage: StorageConfig = StorageConfig()
    clock: ClockConfig = ClockConfig()
    watchdog: WatchdogConfig = WatchdogConfig()
    prefilter: PrefilterConfig = PrefilterConfig()
    metadata_fetch: MetadataFetchConfig = MetadataFetchConfig()
    rpc: RpcConfig = RpcConfig()
    screening: ScreeningConfig = ScreeningConfig()
    tracking: TrackingConfig = TrackingConfig()
    health: HealthConfig = HealthConfig()
    wallets: WalletConfig = WalletConfig()
    news: NewsConfig = NewsConfig()


# Las secciones se DERIVAN de `AppConfig`, no se listan a mano.
#
# Antes esto era un diccionario escrito aparte, y el 2026-08-24 costó un rato de depuración:
# añadí `tracking` a `AppConfig` y me olvidé de añadirlo aquí. El resultado no fue un error —
# fue que toda la sección se quedó con sus valores por defecto, ignorando el TOML y el entorno,
# **en silencio**. Con `enabled = False` por defecto, el seguimiento de precios simplemente no
# existía mientras la configuración decía que sí.
#
# Una lista paralela que hay que acordarse de actualizar es un fallo esperando su turno. Con esto,
# añadir un campo a `AppConfig` basta para que sea configurable.
_SECTIONS: dict[str, type] = {f.name: f.type for f in fields(AppConfig) if is_dataclass(f.type)}

_SCALARS: tuple[str, ...] = tuple(f.name for f in fields(AppConfig) if not is_dataclass(f.type))


def _coerce(value: str, target_type: Any) -> Any:
    """Convierte un valor de entorno (siempre `str`) al tipo declarado en el dataclass."""
    origin = getattr(target_type, "__origin__", None)
    if origin is Union:  # p. ej. `float | None`
        args = [a for a in target_type.__args__ if a is not type(None)]
        target_type = args[0] if args else str
        origin = getattr(target_type, "__origin__", None)
    if target_type is bool:
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if target_type is int:
        return int(value)
    if target_type is float:
        return float(value)
    if target_type is tuple or origin is tuple:
        subtype = getattr(target_type, "__args__", (str,))[0]
        return tuple(_coerce(v.strip(), subtype) for v in value.split(",") if v.strip())
    return value


def _build_section(cls: type, data: dict[str, Any], section: str) -> Any:
    """Construye una sección aplicando, por orden: defaults < TOML < entorno."""
    kwargs: dict[str, Any] = {}
    for f in fields(cls):
        if f.name in data:
            raw = data[f.name]
            kwargs[f.name] = tuple(raw) if isinstance(raw, list) else raw
        env_key = f"{ENV_PREFIX}{ENV_SEP}{section}{ENV_SEP}{f.name}".upper()
        if env_key in os.environ:
            kwargs[f.name] = _coerce(os.environ[env_key], f.type)
    return cls(**kwargs)


def load_config(path: "str | Path | None" = None) -> AppConfig:
    """Carga la configuración. `path` ausente o inexistente ⇒ sólo defaults + entorno."""
    data: dict[str, Any] = {}
    if path is not None:
        p = Path(path)
        if p.is_file():
            with p.open("rb") as fh:
                data = tomllib.load(fh)

    kwargs: dict[str, Any] = {
        name: _build_section(cls, data.get(name) or {}, name) for name, cls in _SECTIONS.items()
    }
    for name in _SCALARS:
        if name in data:
            kwargs[name] = data[name]
        env_key = f"{ENV_PREFIX}{ENV_SEP}{name}".upper()
        if env_key in os.environ:
            kwargs[name] = os.environ[env_key]
    return AppConfig(**kwargs)
