"""Configuración, relojes y watchdog del event loop."""

import asyncio

from memecoin.clock import Clock, ClockReading, FrozenClock
from memecoin.config import load_config
from memecoin.ingest.metadata_fetcher import normalize_uri
from memecoin.loop_watchdog import LoopWatchdog


def test_defaults_sin_fichero():
    cfg = load_config(None)
    assert cfg.pumpportal.subscriptions == ("subscribeNewToken", "subscribeMigration")
    assert cfg.queue.maxsize == 10_000


def test_toml_sobreescribe_defaults(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        'env = "prod"\n'
        "[queue]\nmaxsize = 77\n"
        '[pumpportal]\nsubscriptions = ["subscribeNewToken"]\n',
        encoding="utf-8",
    )
    cfg = load_config(p)
    assert cfg.env == "prod"
    assert cfg.queue.maxsize == 77
    assert cfg.pumpportal.subscriptions == ("subscribeNewToken",)


def test_entorno_gana_al_toml_y_convierte_tipos(tmp_path, monkeypatch):
    p = tmp_path / "c.toml"
    p.write_text("[queue]\nmaxsize = 77\n", encoding="utf-8")
    monkeypatch.setenv("MEMECOIN__QUEUE__MAXSIZE", "123")
    monkeypatch.setenv("MEMECOIN__WATCHDOG__ALERT_P99_MS", "12.5")
    monkeypatch.setenv("MEMECOIN__METADATA_FETCH__ENABLED", "false")
    monkeypatch.setenv(
        "MEMECOIN__PUMPPORTAL__SUBSCRIPTIONS", "subscribeNewToken,subscribeMigration"
    )
    cfg = load_config(p)
    assert cfg.queue.maxsize == 123 and isinstance(cfg.queue.maxsize, int)
    assert cfg.watchdog.alert_p99_ms == 12.5
    assert cfg.metadata_fetch.enabled is False
    assert cfg.pumpportal.subscriptions == ("subscribeNewToken", "subscribeMigration")


def test_secretos_solo_por_entorno(monkeypatch):
    """§7.1: si un secreto acaba en el TOML, acaba en git."""
    assert load_config(None).health.telegram_bot_token == ""
    monkeypatch.setenv("MEMECOIN__HEALTH__TELEGRAM_BOT_TOKEN", "123:abc")
    assert load_config(None).health.telegram_bot_token == "123:abc"


def test_clock_reading_roundtrip():
    c = ClockReading(t_mono_ns=5, t_wall_ns=9, clock_offset_ms=2.5)
    assert ClockReading.from_dict(c.to_dict()) == c


def test_offset_none_se_conserva_como_none():
    """ADR-0006: sin calibración, `None`. Nunca un cero que finja estar sincronizado."""
    c = ClockReading(t_mono_ns=1, t_wall_ns=2, clock_offset_ms=None)
    assert ClockReading.from_dict(c.to_dict()).clock_offset_ms is None


def test_clock_read_da_dos_relojes_distintos():
    r = Clock().read()
    assert r.t_mono_ns > 0 and r.t_wall_ns > 0
    # El wall clock es un timestamp Unix; el monotonic tiene origen arbitrario y es mucho menor.
    assert r.t_wall_ns > 1_700_000_000_000_000_000


def test_health_reporta_falta_de_sincronizacion():
    h = Clock().health()
    assert h["clock_synced"] is False and h["clock_offset_ms"] is None


def test_frozen_clock_es_determinista():
    lecturas = [ClockReading(1, 2, None), ClockReading(3, 4, None)]
    fc = FrozenClock(lecturas)
    assert fc.read() == lecturas[0]
    assert fc.read() == lecturas[1]
    assert fc.read() == lecturas[1]  # se queda en la última


async def test_watchdog_mide_lag_bajo_en_bucle_sano():
    w = LoopWatchdog(interval_ms=10.0, window=100, alert_p99_ms=200.0)
    w.start()
    await asyncio.sleep(0.25)
    stats = w.stats()
    await w.stop()
    assert stats["lag_samples"] > 5
    assert not w.is_degraded()


async def test_watchdog_detecta_bloqueo_del_event_loop():
    """El fallo silencioso de §7.6 en su versión de latencia: nada falla, sólo va tarde."""
    import time

    w = LoopWatchdog(interval_ms=10.0, window=100, alert_p99_ms=20.0)
    w.start()
    await asyncio.sleep(0.05)
    time.sleep(0.3)  # llamada bloqueante deliberada dentro del event loop
    await asyncio.sleep(0.05)
    stats = w.stats()
    degraded = w.is_degraded()
    await w.stop()
    assert stats["lag_max_ms"] > 100
    assert degraded


def test_normalize_uri_ipfs_usa_todos_los_gateways():
    urls = normalize_uri("ipfs://QmABC", ("https://ipfs.io/ipfs/", "https://cf.example/ipfs/"))
    assert urls == ["https://ipfs.io/ipfs/QmABC", "https://cf.example/ipfs/QmABC"]


def test_normalize_uri_http_directo_y_esquema_no_soportado():
    assert normalize_uri("https://a.example/m.json", ()) == ["https://a.example/m.json"]
    assert normalize_uri("ar://algo", ("https://ipfs.io/ipfs/",)) == []


# --- Toda seccion de AppConfig tiene que ser configurable (regresion 2026-08-24) --------------


def test_toda_seccion_de_appconfig_es_configurable_por_entorno(monkeypatch):
    """`_SECTIONS` se deriva de `AppConfig`; si se listara a mano, se olvidaria una.

    Paso exactamente eso: anadi `tracking` a `AppConfig` y no a la lista paralela. No fallo
    nada -- la seccion entera se quedo con sus valores por defecto ignorando el TOML y el
    entorno, en silencio. Con `enabled = False` por defecto, el seguimiento de precios no
    existia mientras la configuracion decia que si.
    """
    from dataclasses import fields, is_dataclass

    from memecoin.config import _SECTIONS, AppConfig

    secciones = {f.name for f in fields(AppConfig) if is_dataclass(f.type)}
    assert secciones == set(_SECTIONS), (
        f"secciones inalcanzables por configuracion: {secciones - set(_SECTIONS)}"
    )


def test_una_seccion_nueva_responde_al_entorno(monkeypatch):
    """La prueba de fuego, sobre la seccion que destapo el fallo."""
    from memecoin.config import load_config

    monkeypatch.setenv("MEMECOIN__TRACKING__ENABLED", "true")
    monkeypatch.setenv("MEMECOIN__TRACKING__TICK_S", "2.5")
    cfg = load_config()
    assert cfg.tracking.enabled is True
    assert cfg.tracking.tick_s == 2.5


def test_las_etiquetas_de_checkpoint_son_legibles():
    """Son los nombres de columna del registro contrafactual: t1m, t30m, t1h, t1d."""
    from memecoin.config import TrackingConfig

    cp = dict(TrackingConfig().checkpoints())
    assert cp["t1m"] == 1.0
    assert cp["t30m"] == 30.0
    assert cp["t1h"] == 60.0
    assert cp["t6h"] == 360.0
    assert cp["t1d"] == 1440.0
