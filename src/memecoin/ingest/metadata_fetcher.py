"""Resolución de socials desde el `uri` del token — implementa ADR-0012.

**Etapa TEMPLADA**, nunca el event loop de ingesta (ADR-0004): esto hace red y no puede
garantizar latencia. Cola propia con drop-oldest, concurrencia acotada y token-bucket. Si se
atasca, se retrasan o se pierden resoluciones de metadata —contadas y visibles— pero **jamás un
evento de lanzamiento**.

Por qué existe: si PumpPortal no reenvía los socials en el payload del WebSocket, la señal más
fuerte del sistema (Telegram, HR 5,40, §1.2) vive dentro del JSON al que apunta `uri`, y hay que
ir a buscarla. Ver ADR-0012 para por qué eso obliga a distinguir "no tiene Telegram" de "no lo
sabemos".
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass

import httpx

from ..clock import Clock
from ..config import MetadataFetchConfig
from ..events import build_metadata_event
from ..logging_setup import get_logger
from .queue import DropOldestQueue

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class FetchRequest:
    mint: str
    uri: str
    # Viajan con la peticion para que el veredicto definitivo del FILTRO 0 se pueda calcular al
    # resolver los socials: las reglas de nombre y simbolo son parte del mismo veredicto.
    name: str | None = None
    symbol: str | None = None


class TokenBucket:
    """Limitador de caudal simple. Protege al gateway y a nosotros de un ban."""

    def __init__(self, rate_rps: float, capacity: float | None = None) -> None:
        self._rate = max(rate_rps, 0.001)
        self._capacity = capacity if capacity is not None else max(1.0, rate_rps)
        self._tokens = self._capacity
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                await asyncio.sleep((1.0 - self._tokens) / self._rate)


def normalize_uri(uri: str, gateways: tuple) -> list[str]:
    """Convierte un `uri` en URLs intentables, en orden de preferencia.

    `ipfs://CID` no es descargable tal cual: hay que pasarlo por un gateway. Se devuelven
    varios porque los gateways públicos son lentos y poco fiables, y no queremos que la
    cobertura del dataset dependa de que uno concreto esté en pie.
    """
    uri = uri.strip()
    if uri.startswith("ipfs://"):
        cid = uri[len("ipfs://") :].lstrip("/")
        return [g.rstrip("/") + "/" + cid for g in gateways]
    if uri.startswith(("http://", "https://")):
        return [uri]
    return []


class MetadataFetcher:
    """Pool acotado de workers que resuelven `uri` → socials y emiten `token_metadata`."""

    def __init__(
        self,
        config: MetadataFetchConfig,
        clock: Clock,
        run_id: str,
        emit,
        next_seq,
    ) -> None:
        self._cfg = config
        self._clock = clock
        self._run_id = run_id
        self._emit = emit  # callable(event: dict) -> None
        self._next_seq = next_seq  # callable() -> int
        self._queue = DropOldestQueue(config.queue_maxsize, name="metadata_fetch")
        self._bucket = TokenBucket(config.rate_limit_rps)
        self._client: httpx.AsyncClient | None = None
        self._workers: list[asyncio.Task] = []
        self._ok = 0
        self._failed = 0

    def submit(
        self, mint: str, uri: str, name: str | None = None, symbol: str | None = None
    ) -> bool:
        """Encola una resolución. No bloquea; `False` si hubo que descartar la más antigua."""
        if not self._cfg.enabled or not mint or not uri:
            return False
        return self._queue.put(FetchRequest(mint=mint, uri=uri, name=name, symbol=symbol))

    async def _fetch_one(self, req: FetchRequest) -> None:
        urls = normalize_uri(req.uri, self._cfg.gateways)
        if not urls:
            self._failed += 1
            self._emit(
                build_metadata_event(
                    mint=req.mint,
                    uri=req.uri,
                    metadata={},
                    clock=self._clock.read(),
                    run_id=self._run_id,
                    seq=self._next_seq(),
                    name=req.name,
                    symbol=req.symbol,
                    error="unsupported_uri_scheme",
                )
            )
            return

        t0 = time.perf_counter()
        last_error = "no_attempt"
        for url in urls:
            await self._bucket.acquire()
            try:
                resp = await self._client.get(url)  # type: ignore[union-attr]
                if resp.status_code != 200:
                    last_error = f"http_{resp.status_code}"
                    continue
                body = resp.content[: self._cfg.max_bytes]
                metadata = json.loads(body)
                if not isinstance(metadata, dict):
                    last_error = "not_a_json_object"
                    continue
                self._ok += 1
                self._emit(
                    build_metadata_event(
                        mint=req.mint,
                        uri=req.uri,
                        metadata=metadata,
                        clock=self._clock.read(),
                        run_id=self._run_id,
                        seq=self._next_seq(),
                        name=req.name,
                        symbol=req.symbol,
                        fetch_ms=round((time.perf_counter() - t0) * 1000, 2),
                    )
                )
                return
            except Exception as exc:
                last_error = type(exc).__name__
                continue

        self._failed += 1
        self._emit(
            build_metadata_event(
                mint=req.mint,
                uri=req.uri,
                metadata={},
                clock=self._clock.read(),
                run_id=self._run_id,
                seq=self._next_seq(),
                fetch_ms=round((time.perf_counter() - t0) * 1000, 2),
                error=last_error,
                name=req.name,
                symbol=req.symbol,
            )
        )

    async def _worker(self, idx: int) -> None:
        while True:
            try:
                req = await self._queue.get()
            except Exception:
                return
            with contextlib.suppress(Exception):
                await self._fetch_one(req)

    async def __aenter__(self) -> MetadataFetcher:
        if not self._cfg.enabled:
            return self
        self._client = httpx.AsyncClient(
            timeout=self._cfg.timeout_s,
            follow_redirects=True,
            headers={"accept": "application/json"},
        )
        self._workers = [
            asyncio.create_task(self._worker(i), name=f"metadata-fetch-{i}")
            for i in range(self._cfg.concurrency)
        ]
        return self

    async def __aexit__(self, *exc_info) -> None:
        self._queue.close()
        for t in self._workers:
            t.cancel()
        for t in self._workers:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._workers = []
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def stats(self) -> dict:
        return {
            "metadata_fetch_ok": self._ok,
            "metadata_fetch_failed": self._failed,
            "metadata_fetch_queue": len(self._queue),
            "metadata_fetch_dropped": self._queue.dropped_total,
        }
