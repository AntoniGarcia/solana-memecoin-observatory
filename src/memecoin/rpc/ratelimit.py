"""Limitador de caudal por token-bucket.

Dimensiona la etapa templada a la cuota real del proveedor (ADR-0004). Helius Free son **10 RPS**;
el endpoint público de Solana devuelve 429 casi inmediatamente en `getTokenLargestAccounts`
—comprobado el 2026-08-21—, así que sin esto el screening no es que vaya lento: no funciona.

El bucket permite ráfagas hasta `capacity` y luego se ajusta al caudal sostenido. Es lo correcto
para este caso: los lanzamientos llegan a ráfagas, y queremos absorberlas sin pasarnos de cuota.
"""

from __future__ import annotations

import asyncio
import time


class TokenBucket:
    """Token-bucket asíncrono. `acquire()` espera hasta que haya crédito disponible."""

    def __init__(self, rate_rps: float, capacity: float | None = None) -> None:
        if rate_rps <= 0:
            raise ValueError("rate_rps debe ser > 0")
        self._rate = rate_rps
        self._capacity = capacity if capacity is not None else max(1.0, rate_rps)
        self._tokens = self._capacity
        self._last = time.monotonic()
        self._lock = asyncio.Lock()
        self._waits = 0
        self._wait_time_s = 0.0

    async def acquire(self, n: float = 1.0) -> None:
        """Consume `n` tokens, esperando lo necesario. Nunca lanza."""
        async with self._lock:
            while True:
                now = time.monotonic()
                self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
                self._last = now
                if self._tokens >= n:
                    self._tokens -= n
                    return
                espera = (n - self._tokens) / self._rate
                self._waits += 1
                self._wait_time_s += espera
                # El lock se mantiene a propósito: serializa a los que esperan y evita que
                # todos despierten a la vez para volver a competir por el mismo token.
                await asyncio.sleep(espera)

    def try_acquire(self, n: float = 1.0) -> bool:
        """Versión sin espera. `False` si no hay crédito ahora mismo."""
        now = time.monotonic()
        self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens >= n:
            self._tokens -= n
            return True
        return False

    def stats(self) -> dict:
        return {
            "bucket_rate_rps": self._rate,
            "bucket_tokens": round(self._tokens, 2),
            "bucket_waits": self._waits,
            "bucket_wait_total_s": round(self._wait_time_s, 2),
        }
