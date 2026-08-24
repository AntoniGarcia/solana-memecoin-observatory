"""Dead-man's switch y alertas por Telegram (ARQUITECTURA.md §3, §7.6).

§7.6 lo dice con precisión: *"El fallo que no avisa es el peligroso"*. Un bot que muere a las
03:00 y nadie se entera pierde una noche entera de datos, y en un dataset de ocho semanas eso no
se recupera.

Dos mecanismos complementarios:

- **healthchecks.io** — dead-man's switch. Nosotros hacemos ping periódico; si dejamos de
  hacerlo, *ellos* avisan. Es la única forma de detectar que el proceso está muerto, porque un
  proceso muerto no puede avisar de nada.
- **Telegram** — alertas activas de lo que sí podemos detectar estando vivos.

Regla de este módulo: **ningún fallo de aquí puede tumbar el bot**. Que Telegram esté caído no
es razón para dejar de capturar datos. Todo va envuelto en `try/except` a propósito.
"""

from __future__ import annotations

import asyncio
import contextlib

import httpx

from .config import HealthConfig
from .logging_setup import get_logger

log = get_logger(__name__)


class HealthReporter:
    """Heartbeat periódico + notificaciones. Todo opcional: sin configurar, no-op silencioso."""

    def __init__(self, config: HealthConfig) -> None:
        self._cfg = config
        self._client: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._stats_provider = None

    def set_stats_provider(self, fn) -> None:
        """Función sin argumentos que devuelve un dict de estado para el heartbeat."""
        self._stats_provider = fn

    async def __aenter__(self) -> HealthReporter:
        self._client = httpx.AsyncClient(timeout=self._cfg.request_timeout_s)
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.stop()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ping(self, suffix: str = "") -> None:
        """Ping al dead-man's switch. Silencioso si no está configurado."""
        if not self._cfg.healthchecks_url or self._client is None:
            return
        url = self._cfg.healthchecks_url.rstrip("/") + (f"/{suffix}" if suffix else "")
        try:
            await self._client.get(url)
        except Exception as exc:
            log.warning("healthcheck_ping_failed", extra={"error": str(exc)[:200]})

    async def notify(self, text: str) -> None:
        """Mensaje a Telegram. Silencioso si no está configurado."""
        if not (self._cfg.telegram_bot_token and self._cfg.telegram_chat_id):
            return
        if self._client is None:
            return
        url = f"https://api.telegram.org/bot{self._cfg.telegram_bot_token}/sendMessage"
        try:
            await self._client.post(
                url,
                json={
                    "chat_id": self._cfg.telegram_chat_id,
                    "text": text[:4000],
                    "disable_web_page_preview": True,
                },
            )
        except Exception as exc:
            log.warning("telegram_notify_failed", extra={"error": str(exc)[:200]})

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(Exception):
                await self.ping()
                if self._stats_provider is not None:
                    log.info("heartbeat", extra=self._stats_provider())
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self._cfg.heartbeat_interval_s)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._heartbeat_loop(), name="heartbeat")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
