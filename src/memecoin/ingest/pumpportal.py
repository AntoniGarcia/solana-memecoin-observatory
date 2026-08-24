"""Cliente WebSocket de PumpPortal — el oído del sistema (ARQUITECTURA.md §4 Sprint 1).

Cuatro restricciones mandan sobre este módulo:

1. **UNA SOLA CONEXIÓN.** §4 Sprint 1 avisa: abrir varias gana un ban de una hora. No hay
   reconexión especulativa, ni conexión de respaldo, ni reintentos en paralelo.
2. **Reconexión con backoff exponencial y jitter completo.** Sin jitter, un corte del proveedor
   hace que todos sus clientes vuelvan a la vez y se le caiga otra vez encima.
3. **Detección de socket medio-abierto.** Un TCP puede quedar vivo para el sistema operativo y
   muerto para los datos. El ping del protocolo ayuda pero no siempre lo detecta, así que hay
   además un detector de aplicación: si no llega **ningún** mensaje en `stale_timeout_s`, se
   fuerza la reconexión. Sin esto, la métrica de aceptación del sprint —cero huecos > 30 s—
   puede incumplirse durante horas sin que nada dé error.
4. **Cada hueco se registra como fila.** La métrica se calcula sobre esa tabla, no sobre
   impresiones.

Se suscribe a `subscribeNewToken` **y** `subscribeMigration`. La segunda no es opcional: sin
migraciones no hay etiqueta de graduación y el análisis obligatorio del sprint no se puede hacer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from ..clock import Clock, ClockReading
from ..config import PumpPortalConfig
from ..logging_setup import get_logger

try:  # websockets >= 13
    from websockets.asyncio.client import connect as _default_connect
except ImportError:  # pragma: no cover - fallback para versiones antiguas
    from websockets.client import connect as _default_connect  # type: ignore[no-redef]

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RawMessage:
    """Mensaje crudo con el instante exacto de recepción."""

    payload: Any
    clock: ClockReading


@dataclass(frozen=True, slots=True)
class ConnectionGap:
    """Hueco entre una desconexión y la reconexión efectiva."""

    disconnect_clock: ClockReading
    reconnect_clock: ClockReading
    gap_ms: float
    attempt: int
    reason: str


@dataclass(frozen=True, slots=True)
class Connected:
    """Conexión establecida y suscripciones enviadas."""

    clock: ClockReading
    attempt: int


class PumpPortalClient:
    """Itera indefinidamente sobre mensajes, huecos y reconexiones.

    `connect_factory` se inyecta para poder probar el backoff, los huecos y la detección de
    socket muerto **sin red** (ver `tests/test_pumpportal_client.py`).
    """

    def __init__(
        self,
        config: PumpPortalConfig,
        clock: Clock,
        connect_factory: Callable[..., Any] | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self._cfg = config
        self._clock = clock
        self._connect = connect_factory or _default_connect
        self._sleep = sleep or asyncio.sleep
        self._stop = asyncio.Event()
        self._messages_total = 0
        self._connections_total = 0
        self._gaps_total = 0

    def stop(self) -> None:
        self._stop.set()

    def stats(self) -> dict:
        return {
            "ws_messages_total": self._messages_total,
            "ws_connections_total": self._connections_total,
            "ws_gaps_total": self._gaps_total,
        }

    def _backoff_delay(self, attempt: int) -> float:
        """Backoff exponencial con **jitter completo**: uniforme en [0, cap].

        Full jitter (AWS Architecture Blog) da mejor dispersión que el jitter parcial y evita
        el rebaño atronador cuando el proveedor vuelve.
        """
        cap = min(
            self._cfg.backoff_max_s,
            self._cfg.backoff_initial_s * (self._cfg.backoff_factor**attempt),
        )

        return random.uniform(0, cap)  # noqa: S311

    async def _subscribe(self, ws: Any) -> None:
        for method in self._cfg.subscriptions:
            await ws.send(json.dumps({"method": method}))
            log.info("ws_subscribed", extra={"method": method})

    async def run(self) -> AsyncIterator[RawMessage | ConnectionGap | Connected]:
        """Bucle principal. Nunca termina por un error de red: sólo por `stop()`."""
        attempt = 0
        disconnect_clock: ClockReading | None = None
        disconnect_reason = "initial"

        while not self._stop.is_set():
            if attempt > 0:
                delay = self._backoff_delay(attempt)
                log.warning(
                    "ws_reconnect_backoff",
                    extra={"attempt": attempt, "delay_s": round(delay, 3)},
                )
                await self._sleep(delay)
                if self._stop.is_set():
                    break

            try:
                async with self._connect(
                    self._cfg.url,
                    ping_interval=self._cfg.ping_interval_s,
                    ping_timeout=self._cfg.ping_timeout_s,
                    open_timeout=self._cfg.open_timeout_s,
                    max_size=self._cfg.max_message_bytes,
                ) as ws:
                    await self._subscribe(ws)
                    self._connections_total += 1
                    now = self._clock.read()

                    # El hueco sólo existe si hubo una desconexión previa: la primera
                    # conexión del proceso no es un hueco.
                    if disconnect_clock is not None:
                        gap_ms = (now.t_mono_ns - disconnect_clock.t_mono_ns) / 1e6
                        self._gaps_total += 1
                        yield ConnectionGap(
                            disconnect_clock=disconnect_clock,
                            reconnect_clock=now,
                            gap_ms=gap_ms,
                            attempt=attempt,
                            reason=disconnect_reason,
                        )
                        disconnect_clock = None

                    yield Connected(clock=now, attempt=attempt)
                    attempt = 0  # conexión sana: se reinicia el backoff

                    # El bucle de lectura va EN LÍNEA, no en un generador asíncrono anidado.
                    # Un `async for` sobre otro generador asíncrono no se cierra solo cuando
                    # cancelan al de fuera: deja el interior sin `aclose()` y con el socket
                    # colgando. En un proceso que debe correr ocho semanas seguidas, eso es una
                    # fuga por cada reconexión.
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(
                                ws.recv(), timeout=self._cfg.stale_timeout_s
                            )
                        except TimeoutError as exc:
                            # Silencio prolongado: el socket puede estar vivo para el SO y
                            # muerto para los datos. Reconectamos en vez de esperar.
                            raise _StaleConnection from exc

                        msg_clock = self._clock.read()
                        self._messages_total += 1
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="replace")
                        try:
                            payload = json.loads(raw)
                        except (ValueError, TypeError):
                            payload = {"_unparsed_text": raw[:2000]}
                        yield RawMessage(payload=payload, clock=msg_clock)

                    disconnect_reason = "stopped"

            except asyncio.CancelledError:
                raise
            except _StaleConnection:
                disconnect_reason = "stale_no_messages"
                log.warning(
                    "ws_stale_connection",
                    extra={"stale_timeout_s": self._cfg.stale_timeout_s},
                )
            except Exception as exc:  # el listener no puede morir por un error de red
                disconnect_reason = type(exc).__name__
                log.warning("ws_connection_error", extra={"error": str(exc)[:300]})

            if self._stop.is_set():
                break
            if disconnect_clock is None:
                disconnect_clock = self._clock.read()
            attempt += 1


class _StaleConnection(Exception):
    """No llegaron mensajes en el plazo previsto: se fuerza la reconexión."""


async def drain(client: PumpPortalClient, seconds: float) -> list:
    """Recoge lo que emita el cliente durante N segundos. Sólo para pruebas manuales."""
    out: list = []

    async def _collect() -> None:
        async for item in client.run():
            out.append(item)

    task = asyncio.create_task(_collect())
    await asyncio.sleep(seconds)
    client.stop()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return out
