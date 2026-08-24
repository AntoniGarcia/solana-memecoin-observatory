"""Pool de screening — la ETAPA B de ADR-0004.

Es la pieza que resuelve la contradicción de §2.1: tres round-trips RPC en serie no caben en un
presupuesto de <300 ms, y a 10 RPS el screening topa en ~3,3 tokens/s mientras llegan ~27
lanzamientos/min a ráfagas.

La solución no es ir más rápido —10 RPS es una cuota del proveedor, no una limitación nuestra—
sino sacarlo del camino crítico:

- La ingesta **nunca** espera al screening. `submit()` no bloquea.
- Si el pool se atasca, se retrasan o se descartan screenings —contados y visibles— pero jamás un
  evento de lanzamiento.
- La latencia del screening se **mide y se registra**; no se presupuesta, porque depende de un
  tercero.

El muestreo (ADR-0001) es **determinista por hash del mint**, no aleatorio. Esa decisión importa:
un `random()` haría que el replay analizara un subconjunto distinto en cada ejecución y rompería
tanto la reproducibilidad de ADR-0007 como el brazo de control de ADR-0010. Con hash, el mismo
mint entra o no entra siempre igual, y la decisión se puede recomputar meses después.

**El screening se difiere `delay_s` segundos.** Medido el 2026-08-24: el WebSocket nos entrega el
lanzamiento antes de que el nodo RPC tenga la cuenta en `confirmed`, y a t=0 el nodo responde
"mint no encontrado" o "not a Token mint" sobre mints que existen y que minutos después se leen
sin problema. La espera va en una **etapa de liberación aparte**, no dentro del worker: dormir en
el worker ocuparía su plaza y limitaría el caudal a `concurrency / delay_s` tokens por segundo,
que con 4 workers y 30 s serían 0,13/s contra los ~0,45/s que llegan.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time

from ..clock import Clock
from ..config import ScreeningConfig
from ..events import build_screening_event
from ..ingest.queue import DropOldestQueue
from ..logging_setup import get_logger
from ..rpc.client import SolanaRpcClient
from .onchain import OnchainScreener, ScreeningRequest
from .rules import ConcentrationThresholds

log = get_logger(__name__)


def inclusion_probability(mint: str, sample_rate: float, seed: str = "") -> tuple[bool, float]:
    """¿Entra este mint en la muestra? Determinista: mismo mint ⇒ misma respuesta, siempre.

    Devuelve `(incluido, probabilidad)`. La probabilidad se guarda en la fila para poder
    reponderar sin sesgo (ADR-0001 punto 4).
    """
    if sample_rate >= 1.0:
        return True, 1.0
    if sample_rate <= 0.0:
        return False, 0.0
    h = hashlib.blake2b(f"{seed}:{mint}".encode(), digest_size=8).digest()
    # Uniforme en [0,1) a partir del hash.
    u = int.from_bytes(h, "big") / 2**64
    return u < sample_rate, sample_rate


class ScreeningWorkerPool:
    """Cola acotada + N workers detrás de la cuota RPS y del contable de créditos."""

    def __init__(
        self,
        config: ScreeningConfig,
        rpc: SolanaRpcClient,
        clock: Clock,
        run_id: str,
        emit,
        next_seq,
    ) -> None:
        self._cfg = config
        self._clock = clock
        self._run_id = run_id
        self._emit = emit
        self._next_seq = next_seq
        # Dos etapas. `_pending` acota y descarta (drop-oldest) lo que no cabe; `_ready` sólo
        # amortigua entre el liberador y los workers, así que basta con que sea pequeña.
        self._pending = DropOldestQueue(config.queue_maxsize, name="screening")
        self._ready: asyncio.Queue = asyncio.Queue(maxsize=max(2, config.concurrency * 2))
        self._screener = OnchainScreener(
            rpc,
            ConcentrationThresholds(
                max_top10_pct=config.max_top10_pct,
                min_float_pct=config.min_float_pct,
                top_n=config.top_n,
            ),
            cache_size=config.cache_size,
        )
        self._workers: list[asyncio.Task] = []
        self._releaser: asyncio.Task | None = None
        self._submitted = 0
        self._skipped_by_sampling = 0
        self._completed = 0
        self._started_at = time.monotonic()

    def submit(self, mint: str, bonding_curve_key: str | None = None) -> bool:
        """Encola un screening. **No bloquea** — se llama desde el camino de procesamiento."""
        if not self._cfg.enabled or not mint:
            return False
        incluido, prob = inclusion_probability(mint, self._cfg.sample_rate, self._cfg.sample_seed)
        if not incluido:
            self._skipped_by_sampling += 1
            return False
        self._submitted += 1
        encolado_en = time.monotonic()
        return self._pending.put((encolado_en, ScreeningRequest(mint, bonding_curve_key), prob))

    async def _release_loop(self) -> None:
        """Mueve peticiones de `_pending` a `_ready` cuando han cumplido su espera.

        El retraso es constante, así que el orden FIFO de la cola ya es el orden de vencimiento:
        basta con mirar la cabeza y dormir lo que le falte. Si los workers van saturados, el
        `put` en `_ready` frena aquí y el descarte ocurre donde debe — en la cola acotada.
        """
        while True:
            try:
                encolado_en, req, prob = await self._pending.get()
            except Exception:
                return
            restante = (encolado_en + self._cfg.delay_s) - time.monotonic()
            if restante > 0:
                await asyncio.sleep(restante)
            await self._ready.put((encolado_en, req, prob))

    async def _worker(self, idx: int) -> None:
        while True:
            try:
                encolado_en, req, prob = await self._ready.get()
            except Exception:
                return
            try:
                resultado = await self._screener.screen(req)
                # Cuánto se esperó de verdad, no cuánto se pidió esperar. Es lo que permite
                # recalibrar `delay_s` con datos: si los fallos desaparecen a partir de cierta
                # espera, la propia tabla lo dice.
                resultado["screening_waited_ms"] = round((time.monotonic() - encolado_en) * 1000, 1)
                resultado["screening_delay_s"] = self._cfg.delay_s
                self._emit(
                    build_screening_event(
                        mint=req.mint,
                        screening=resultado,
                        clock=self._clock.read(),
                        run_id=self._run_id,
                        seq=self._next_seq(),
                        inclusion_prob=prob,
                    )
                )
                self._completed += 1
            except Exception as exc:  # un worker no puede morir y dejar la cola sin consumir
                log.error(
                    "screening_worker_error",
                    extra={"worker": idx, "mint": req.mint, "error": str(exc)[:200]},
                )

    async def __aenter__(self) -> ScreeningWorkerPool:
        if not self._cfg.enabled:
            return self
        self._workers = [
            asyncio.create_task(self._worker(i), name=f"screening-{i}")
            for i in range(self._cfg.concurrency)
        ]
        self._releaser = asyncio.create_task(self._release_loop(), name="screening-release")
        return self

    async def __aexit__(self, *exc_info) -> None:
        self._pending.close()
        tareas = [*self._workers, *([self._releaser] if self._releaser else [])]
        for t in tareas:
            t.cancel()
        for t in tareas:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._workers = []
        self._releaser = None

    def stats(self) -> dict:
        s = {
            "screening_submitted": self._submitted,
            "screening_completed": self._completed,
            "screening_skipped_sampling": self._skipped_by_sampling,
            # `queue_size` son los que aún cumplen su espera; `ready` los que ya vencieron y
            # esperan worker. Si `ready` crece de forma sostenida, el cuello es la cuota RPS,
            # no el retraso.
            "screening_queue_size": len(self._pending),
            "screening_queue_dropped": self._pending.dropped_total,
            "screening_ready_size": self._ready.qsize(),
            "screening_delay_s": self._cfg.delay_s,
        }
        s.update(self._screener.stats())
        return s

    def elapsed_s(self) -> float:
        return time.monotonic() - self._started_at
