"""Monitor de lag del event loop.

Esto no está en ARQUITECTURA.md y debería. §2.1 fija un presupuesto de <300 ms para el plano
rápido y §2.2 lo defiende bien, pero **no incluye ninguna forma de saber si se cumple**.

En un proceso `asyncio`, una sola llamada bloqueante —un `json.loads` de un payload enorme, un
`open()` que espera al disco, una resolución DNS síncrona— para el bucle entero. No lanza
ninguna excepción, no aparece en ningún log, y todas las tareas quedan retrasadas exactamente
lo que dure. El sistema sigue funcionando; sólo va tarde. Es el fallo silencioso del §7.6 en su
versión de latencia.

La medición es simple y barata: una tarea duerme un intervalo fijo y compara lo que tardó
realmente con lo que pidió. La diferencia es el tiempo que el bucle estuvo ocupado sin poder
atenderla, es decir, el lag. Si el p99 se dispara, hay algo bloqueante en el bucle.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque


class LoopWatchdog:
    """Mide el retraso del event loop mediante sondeo periódico."""

    def __init__(
        self,
        interval_ms: float = 100.0,
        window: int = 6_000,
        alert_p99_ms: float = 50.0,
    ) -> None:
        self._interval_s = interval_ms / 1000.0
        self._samples: deque[float] = deque(maxlen=window)
        self._alert_p99_ms = alert_p99_ms
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._max_ms = 0.0

    async def _run(self) -> None:
        while not self._stop.is_set():
            t0 = time.perf_counter()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval_s)
                return  # se pidió parar
            except TimeoutError:
                pass
            elapsed_s = time.perf_counter() - t0
            lag_ms = max(0.0, (elapsed_s - self._interval_s) * 1000.0)
            self._samples.append(lag_ms)
            self._max_ms = max(self._max_ms, lag_ms)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="loop-watchdog")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    @staticmethod
    def _percentile(sorted_vals: list[float], q: float) -> float:
        if not sorted_vals:
            return 0.0
        idx = min(len(sorted_vals) - 1, max(0, round(q * (len(sorted_vals) - 1))))
        return sorted_vals[idx]

    def stats(self) -> dict:
        vals = sorted(self._samples)
        return {
            "lag_samples": len(vals),
            "lag_p50_ms": round(self._percentile(vals, 0.50), 3),
            "lag_p99_ms": round(self._percentile(vals, 0.99), 3),
            "lag_max_ms": round(self._max_ms, 3),
        }

    def is_degraded(self) -> bool:
        """`True` si el p99 supera el umbral: hay algo bloqueando el bucle."""
        return self.stats()["lag_p99_ms"] > self._alert_p99_ms

    def reset_max(self) -> None:
        self._max_ms = 0.0
