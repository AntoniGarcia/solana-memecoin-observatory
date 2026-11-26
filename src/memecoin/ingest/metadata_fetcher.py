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
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from ..clock import Clock
from ..config import MetadataFetchConfig
from ..events import build_metadata_event
from ..logging_setup import get_logger
from ..screening.worker import inclusion_probability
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
    selection: str = "sample"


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
        parsed = urlsplit(uri)
        # Only public canonical content links are portable. Never forward query credentials
        # or reinterpret arbitrary HTTP paths as IPFS content.
        if (
            parsed.hostname in {"ipfs.io", "cloudflare-ipfs.com", "dweb.link", "ipfs.filebase.io"}
            and not parsed.query
            and not parsed.username
            and not parsed.password
            and parsed.path.startswith("/ipfs/")
            and parsed.path.removeprefix("/ipfs/")
            and gateways
        ):
            content_path = parsed.path.removeprefix("/ipfs/")
            return [g.rstrip("/") + "/" + content_path for g in gateways]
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
        self._cooldown_until = 0.0
        self._rate_limited = 0
        self._origins = {}
        self._submitted = self._skipped = self._expired = 0
        self._deferred = OrderedDict()
        self._screen_pass_submitted = 0
        self._priority_submitted = 0
        self._last_success = time.monotonic()

    def selection(self, mint):
        return inclusion_probability(mint, self._cfg.sample_rate, self._cfg.sample_seed)

    async def _download(self, url):
        # A 429 pauses this origin across workers, without blocking unrelated hosts.
        origin = urlsplit(url).netloc.lower()
        state = self._origins.setdefault(origin, {"lock": asyncio.Lock(), "until": 0.0})
        async with state["lock"]:
            delay = state["until"] - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            await self._bucket.acquire()
            async with self._client.stream("GET", url) as response:
                if response.status_code == 429:
                    retry = response.headers.get("Retry-After", "60")
                    try:
                        delay = float(retry)
                    except ValueError:
                        try:
                            delay = parsedate_to_datetime(retry).timestamp() - time.time()
                        except (TypeError, ValueError, OverflowError):
                            delay = 60
                    state["until"] = time.monotonic() + (
                        max(60, delay) if math.isfinite(delay) else 60
                    )
                    self._cooldown_until = max(self._cooldown_until, state["until"])
                    self._rate_limited += 1
                    return 429, b""
                if response.status_code != 200:
                    return response.status_code, b""
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    body.extend(chunk)
                    if len(body) > self._cfg.max_bytes:
                        raise ValueError("metadata exceeds configured size")
                return 200, bytes(body)

    def submit(
        self, mint: str, uri: str, name: str | None = None, symbol: str | None = None
    ) -> bool:
        """Encola una resolución. No bloquea; `False` si hubo que descartar la más antigua."""
        if not self._cfg.enabled or not mint or not uri:
            return False
        if not self.selection(mint)[0]:
            self._skipped += 1
            now = time.monotonic()
            while self._deferred and (
                len(self._deferred) >= 2048
                or now - next(iter(self._deferred.values()))[0] > self._cfg.max_age_s
            ):
                self._deferred.popitem(last=False)
            self._deferred[mint] = (now, FetchRequest(mint, uri, name, symbol, "screen_pass"))
            self._deferred.move_to_end(mint)
            return False
        self._submitted += 1
        return self._queue.put(
            (time.monotonic(), FetchRequest(mint=mint, uri=uri, name=name, symbol=symbol))
        )

    def submit_priority(
        self,
        mint: str,
        uri: str,
        name: str | None = None,
        symbol: str | None = None,
        selection: str = "prefilter_pass",
    ) -> bool:
        """Encola directamente un candidato aprobado por el prefiltro t=0."""
        if not self._cfg.enabled or not mint or not uri:
            return False
        self._deferred.pop(mint, None)
        self._submitted += 1
        self._priority_submitted += 1
        return self._queue.put(
            (
                time.monotonic(),
                FetchRequest(mint=mint, uri=uri, name=name, symbol=symbol, selection=selection),
            )
        )

    def screen_result(self, mint, passed):
        """Use the original deadline and queue; do not charge RPC or backdate the result."""
        deferred = self._deferred.pop(mint, None)
        if passed and deferred and time.monotonic() - deferred[0] <= self._cfg.max_age_s:
            self._submitted += 1
            self._screen_pass_submitted += 1
            return self._queue.put(deferred)
        return False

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
                | {"metadata_selection": req.selection}
            )
            return

        t0 = time.perf_counter()
        last_error = "no_attempt"
        for url in urls:
            try:
                status, body = await self._download(url)
                if status != 200:
                    last_error = f"http_{status}"
                    continue
                metadata = json.loads(body)
                if not isinstance(metadata, dict):
                    last_error = "not_a_json_object"
                    continue
                self._ok += 1
                self._last_success = time.monotonic()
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
                    | {
                        "metadata_gateway": urlsplit(url).hostname,
                        "metadata_selection": req.selection,
                    }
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
            | {"metadata_selection": req.selection}
        )

    async def _worker(self, idx: int) -> None:
        while True:
            try:
                queued, req = await self._queue.get()
            except Exception:
                return
            remaining = self._cfg.max_age_s - (time.monotonic() - queued)
            try:
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    await self._fetch_one(req)
            except TimeoutError:
                self._expired += 1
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
                        error="metadata_deadline_exceeded",
                    )
                    | {"metadata_selection": req.selection}
                )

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
            "metadata_fetch_rate_limited": self._rate_limited,
            "metadata_fetch_cooldown_s": max(0, round(self._cooldown_until - time.monotonic())),
            "metadata_fetch_queue": len(self._queue),
            "metadata_fetch_dropped": self._queue.dropped_total,
            "metadata_fetch_submitted": self._submitted,
            "metadata_fetch_priority_submitted": self._priority_submitted,
            "metadata_fetch_screen_pass_submitted": self._screen_pass_submitted,
            "metadata_fetch_skipped_sampling": self._skipped,
            "metadata_fetch_expired": self._expired,
            "metadata_fetch_queue_limit": self._cfg.queue_maxsize,
            "metadata_fetch_sample_rate": self._cfg.sample_rate,
            "metadata_fetch_success_age_s": round(time.monotonic() - self._last_success),
        }
