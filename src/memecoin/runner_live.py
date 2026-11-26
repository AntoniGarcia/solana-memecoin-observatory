"""Runner del plano rápido — entrypoint del Sprint 1.

Ensambla las piezas respetando las reglas de ARQUITECTURA.md §2.1:

- **Un solo proceso asyncio.** Sin saltos HTTP internos, estado en memoria (§2.2).
- **Nada bloqueante en el event loop.** El disco lo toca un hilo (`JsonlWriter`), NTP otro
  (`Clock`), y la resolución de metadata va en etapa templada con cuota (ADR-0004).
- **Todo lo que se ve se registra**, se opere o no. En este sprint no se opera nada: no hay
  wallet, no se firma, no se envía. La regla de §4 se mantiene intacta.

Apagado ordenado con SIGINT/SIGTERM: vaciar la cola del escritor antes de salir es lo que evita
perder los últimos segundos de datos en cada reinicio, que sobre ocho semanas de reinicios no es
un detalle.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import platform
import signal
import sys
import time
import uuid
from collections import OrderedDict
from dataclasses import replace

from . import __version__
from .clock import Clock
from .config import AppConfig, load_config, load_env_file
from .events import (
    EV_TOKEN_LAUNCH,
    EV_TOKEN_METADATA,
    EV_TOKEN_MIGRATION,
    build_gap_event,
    build_loop_lag_event,
    build_queue_drop_event,
    build_run_start_event,
)
from .filters.prefilter import CreatorTracker, PrefilterThresholds, evaluate_launch
from .health import HealthReporter
from .ingest.metadata_fetcher import MetadataFetcher
from .ingest.pumpportal import Connected, ConnectionGap, PumpPortalClient, RawMessage
from .ingest.queue import DropOldestQueue
from .logging_setup import get_logger, setup_logging
from .loop_watchdog import LoopWatchdog
from .operations.control import atomic_json
from .pipeline import Pipeline
from .rpc.client import SolanaRpcClient
from .rpc.persistent import accountant_from_config
from .screening.worker import ScreeningWorkerPool
from .storage.jsonl_writer import JsonlWriter
from .tracking.tracker import PriceTracker

log = get_logger(__name__)

GAP_ALERT_MS = 30_000.0  # métrica de aceptación del Sprint 1: cero huecos > 30 s


class LiveRunner:
    def __init__(self, config: AppConfig) -> None:
        self.cfg = config
        self.run_id = uuid.uuid4().hex[:16]
        self.clock = Clock(
            ntp_server=config.clock.ntp_server,
            sync_interval_s=config.clock.ntp_sync_interval_s,
            timeout_s=config.clock.ntp_timeout_s,
        )
        self.writer = JsonlWriter(
            raw_dir=config.storage.raw_dir,
            queue_maxsize=config.storage.writer_queue_maxsize,
            fsync_every_n=config.storage.fsync_every_n,
        )
        self.pipeline = Pipeline(run_id=self.run_id)
        self.ingest_queue = DropOldestQueue(config.queue.maxsize, name="ingest")
        self.watchdog = LoopWatchdog(
            interval_ms=config.watchdog.interval_ms,
            window=config.watchdog.window,
            alert_p99_ms=config.watchdog.alert_p99_ms,
        )
        self.health = HealthReporter(config.health)
        self.client = PumpPortalClient(config.pumpportal, self.clock)
        self.fetcher = MetadataFetcher(
            replace(
                config.metadata_fetch,
                sample_rate=min(config.metadata_fetch.sample_rate, config.screening.sample_rate),
                sample_seed=config.screening.sample_seed,
            ),
            self.clock,
            self.run_id,
            emit=self.emit,
            next_seq=self.pipeline.next_seq,
        )
        # --- Etapa templada del Sprint 2 (ADR-0004): RPC con cuota y presupuesto ---
        self.accountant = accountant_from_config(config.rpc)
        self.rpc = SolanaRpcClient(
            url=config.rpc.url,
            rate_rps=config.rpc.rate_rps,
            accountant=self.accountant,
            timeout_s=config.rpc.timeout_s,
            max_retries=config.rpc.max_retries,
            commitment=config.rpc.commitment,
        )
        self.screening = ScreeningWorkerPool(
            config.screening,
            self.rpc,
            self.clock,
            self.run_id,
            emit=self.emit,
            next_seq=self.pipeline.next_seq,
        )
        self.tracker = PriceTracker(
            config.tracking,
            self.rpc,
            self.clock,
            self.run_id,
            emit=self.emit,
            next_seq=self.pipeline.next_seq,
        )
        self.creators = CreatorTracker(config.prefilter.state_path)
        self._prefilter_th = PrefilterThresholds(
            enabled=config.prefilter.enabled,
            reject_mayhem_mode=config.prefilter.reject_mayhem_mode,
            min_initial_vsol=config.prefilter.min_initial_vsol,
            min_dev_sol=config.prefilter.min_dev_sol,
            max_dev_sol=config.prefilter.max_dev_sol,
            max_failed_launches=config.prefilter.max_failed_launches,
            blocked_uri_hosts=tuple(config.prefilter.blocked_uri_hosts),
        )
        self._recent_launches: OrderedDict[str, tuple[str | None, float, str]] = OrderedDict()
        self._stop = asyncio.Event()
        self._gaps_over_threshold = 0

    # --- Emisión ---------------------------------------------------------------------------

    def emit(self, event: dict) -> None:
        """Única vía de escritura.

        No bloquea: si la cola del escritor está llena, se cuenta y se sigue.
        """
        if not self.writer.write(event):
            log.warning("writer_queue_full", extra={"event_type": event.get("event_type")})
            return
        et = event.get("event_type")
        if et == "token_screening":
            self.fetcher.screen_result(event.get("mint"), event.get("rules_decision") == "PASS")
        elif et == EV_TOKEN_METADATA and event.get("metadata_decision") == "PASS":
            mint = event.get("mint")
            cached = self._recent_launches.get(mint) if mint else None
            if cached and cached[2] != "REJECT":
                curva, mono, _ = cached
                self.screening.submit_priority(mint, curva, mono)
                self.tracker.track_fast(mint, curva, mono)

    def stats(self) -> dict:
        s: dict = {"run_id": self.run_id, "version": __version__}
        s.update(self.client.stats())
        s.update(self.pipeline.stats())
        s.update(self.writer.stats())
        s.update(self.watchdog.stats())
        s.update(self.fetcher.stats())
        s.update(self.ingest_queue.stats())
        s.update(self.screening.stats())
        s.update(self.tracker.stats())
        s.update(self.rpc.stats())
        s.update(self.clock.health())
        s["gaps_over_30s"] = self._gaps_over_threshold
        return s

    # --- Tareas ----------------------------------------------------------------------------

    async def _ingest_task(self) -> None:
        """Lee del WebSocket y encola. Lo más corto posible: es el camino crítico."""
        async for item in self.client.run():
            if isinstance(item, RawMessage):
                self.ingest_queue.put(item)
            elif isinstance(item, ConnectionGap):
                if item.gap_ms > GAP_ALERT_MS:
                    self._gaps_over_threshold += 1
                    log.error("gap_over_threshold", extra={"gap_ms": round(item.gap_ms, 1)})
                    await self.health.notify(
                        f"[{self.cfg.env}] Hueco de reconexion de "
                        f"{item.gap_ms / 1000:.1f}s (metrica del sprint: <30s)"
                    )
                self.emit(
                    build_gap_event(
                        clock=item.reconnect_clock,
                        run_id=self.run_id,
                        seq=self.pipeline.next_seq(),
                        disconnect_t_mono_ns=item.disconnect_clock.t_mono_ns,
                        disconnect_t_wall_ns=item.disconnect_clock.t_wall_ns,
                        gap_ms=item.gap_ms,
                        attempt=item.attempt,
                        reason=item.reason,
                    )
                )
            elif isinstance(item, Connected):
                log.info("ws_connected", extra={"attempt": item.attempt})
            if self._stop.is_set():
                break

    async def _process_task(self) -> None:
        """Deriva, filtra y escribe. Todo en memoria y sin red (etapa A, ADR-0004)."""
        while not self._stop.is_set():
            try:
                msg = await asyncio.wait_for(self.ingest_queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            except Exception:
                return

            for ev in self.pipeline.process_message(msg.payload, msg.clock):
                et = ev.get("event_type")
                mint = ev.get("mint")
                if et == EV_TOKEN_MIGRATION and mint:
                    self.creators.record_migration(mint)
                if et == EV_TOKEN_LAUNCH and mint:
                    prior_l, prior_g = self.creators.record_launch(mint, ev.get("creator"))
                    verdict = evaluate_launch(
                        ev,
                        self._prefilter_th,
                        prior_launches=prior_l,
                        prior_graduations=prior_g,
                    )
                    ev.update(verdict.to_dict())
                    selected, probability = self.fetcher.selection(mint)
                    ev["metadata_sample_selected"] = selected
                    ev["metadata_sample_probability"] = probability
                    ev["metadata_sample_seed"] = self.cfg.screening.sample_seed
                    curva = (ev.get("raw") or {}).get("bondingCurveKey")
                    mono = time.monotonic()
                    self._recent_launches[mint] = (curva, mono, verdict.decision)
                    if len(self._recent_launches) > 25_000:
                        self._recent_launches.popitem(last=False)
                self.emit(ev)
                # Etapa templada: si faltan socials, se pide el `uri` fuera del camino crítico.
                if (
                    et == EV_TOKEN_LAUNCH
                    and ev.get("socials_source") == "pending_uri"
                    and ev.get("uri")
                    and mint
                ):
                    if (
                        self.cfg.prefilter.priority_metadata
                        and ev.get("prefilter_decision") == "PASS"
                    ):
                        self.fetcher.submit_priority(
                            mint, ev["uri"], ev.get("name"), ev.get("symbol")
                        )
                    else:
                        self.fetcher.submit(mint, ev["uri"], ev.get("name"), ev.get("symbol"))

                # FILTRO 1 (etapa B, ADR-0004) + Registro contrafactual (Sprint 3).
                if et == EV_TOKEN_LAUNCH and mint:
                    curva = (ev.get("raw") or {}).get("bondingCurveKey")
                    if ev.get("proven_creator") and ev.get("prefilter_decision") == "PASS":
                        self.screening.submit_priority(mint, curva)
                        self.tracker.track_fast(mint, curva)
                    self.screening.submit(mint, curva)
                    self.tracker.track(mint, curva)

    async def _report_task(self) -> None:
        """Informe periódico: lag del bucle, descartes y estado general."""
        interval = self.cfg.watchdog.report_interval_s
        while not self._stop.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            if self._stop.is_set():
                break

            await asyncio.to_thread(self.creators.flush)
            await asyncio.to_thread(
                atomic_json,
                "data/operations/listener-status.json",
                {
                    "status": "running",
                    "at": time.time(),
                    "run_id": self.run_id,
                    **self.fetcher.stats(),
                },
            )
            lag = self.watchdog.stats()
            self.emit(
                build_loop_lag_event(
                    clock=self.clock.read(),
                    run_id=self.run_id,
                    seq=self.pipeline.next_seq(),
                    stats=lag,
                )
            )
            if self.watchdog.is_degraded():
                # Algo bloquea el event loop. Es el aviso temprano de que el presupuesto de
                # latencia de §2.1 se está evaporando.
                log.error("event_loop_degraded", extra=lag)
            self.watchdog.reset_max()

            # ADR-0001: avisar ANTES de agotar el presupuesto, no cuando salte el primer 429.
            proyeccion = self.accountant.project_monthly(self.screening.elapsed_s())
            if proyeccion and proyeccion > self.cfg.rpc.monthly_credit_limit:
                log.error(
                    "credit_budget_projection_exceeded",
                    extra={
                        "proyeccion_mensual": round(proyeccion),
                        "limite": self.cfg.rpc.monthly_credit_limit,
                        "factor": round(proyeccion / self.cfg.rpc.monthly_credit_limit, 2),
                        "accion": "activar muestreo: MEMECOIN__SCREENING__SAMPLE_RATE",
                    },
                )

            dropped = self.ingest_queue.drain_drop_report()
            if dropped:
                log.error("ingest_dropped", extra={"dropped_since_last": dropped})
                self.emit(
                    build_queue_drop_event(
                        clock=self.clock.read(),
                        run_id=self.run_id,
                        seq=self.pipeline.next_seq(),
                        queue_name=self.ingest_queue.name,
                        dropped_total=self.ingest_queue.dropped_total,
                        dropped_since_last=dropped,
                    )
                )

    # --- Ciclo de vida ---------------------------------------------------------------------

    async def run(self) -> int:
        try:
            return await self._run()
        finally:
            self.creators.flush()
            self.writer.stop()
            self.clock.stop()

    async def _run(self) -> int:
        setup_logging(self.cfg.log_level)
        self.clock.start()
        self.clock.sync_once()
        self.writer.start()
        self.watchdog.start()

        self.emit(
            build_run_start_event(
                clock=self.clock.read(),
                run_id=self.run_id,
                seq=self.pipeline.next_seq(),
                meta={
                    "version": __version__,
                    "env": self.cfg.env,
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "pid": os.getpid(),
                    "ws_url": self.cfg.pumpportal.url,
                    "subscriptions": list(self.cfg.pumpportal.subscriptions),
                    "metadata_fetch_enabled": self.cfg.metadata_fetch.enabled,
                },
            )
        )
        log.info("runner_start", extra={"run_id": self.run_id, "env": self.cfg.env})

        async with (
            self.health as health,
            self.fetcher,
            self.rpc,
            self.screening,
            self.tracker,
        ):
            health.set_stats_provider(self.stats)
            health.start()
            await health.notify(f"[{self.cfg.env}] listener arrancado — run {self.run_id}")

            tasks = [
                asyncio.create_task(self._ingest_task(), name="ingest"),
                asyncio.create_task(self._process_task(), name="process"),
                asyncio.create_task(self._report_task(), name="report"),
            ]
            stop_task = asyncio.create_task(self._stop.wait())
            done, _ = await asyncio.wait([stop_task, *tasks], return_when=asyncio.FIRST_COMPLETED)
            failed = stop_task not in done
            if failed:
                log.error("runner_task_stopped", extra={"tasks": [t.get_name() for t in done]})
                self._stop.set()
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stop_task

            self.client.stop()
            self.ingest_queue.close()
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t

            await self.watchdog.stop()
            await health.notify(f"[{self.cfg.env}] listener detenido — run {self.run_id}")

        # El escritor se para el último: vacía su cola antes de cerrar.
        log.info("runner_stop", extra=self.stats())
        return 1 if failed else 0

    def request_stop(self) -> None:
        log.info("shutdown_requested")
        self._stop.set()


async def _amain(config: AppConfig, stop_file=None) -> int:
    runner = LiveRunner(config)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, AttributeError):
            # Windows no soporta add_signal_handler; ahí manda el KeyboardInterrupt.
            loop.add_signal_handler(sig, runner.request_stop)

    async def watch_stop():
        from .operations.control import sleep_or_stop

        while not await sleep_or_stop(3600, stop_file):
            pass
        runner.request_stop()

    stop_task = asyncio.create_task(watch_stop()) if stop_file else None
    try:
        return await runner.run()
    except KeyboardInterrupt:  # pragma: no cover
        runner.request_stop()
        return 0
    finally:
        if stop_task:
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stop_task


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Listener del plano rápido (Sprint 1)")
    parser.add_argument(
        "--config", default=os.environ.get("MEMECOIN_CONFIG", "config/default.toml")
    )
    parser.add_argument("--env-file", help="Cargar variables MEMECOIN__ desde un fichero explícito")
    parser.add_argument("--stop-file", help="Archivo local para apagado ordenado")
    args = parser.parse_args(argv)

    if args.env_file:
        load_env_file(args.env_file)
    config = load_config(args.config)
    setup_logging(config.log_level)
    try:
        from .wallets.lock import collector_lock

        with collector_lock(config.storage.raw_dir + "/listener"):
            return asyncio.run(_amain(config, args.stop_file))
    except KeyboardInterrupt:  # pragma: no cover
        return 0


if __name__ == "__main__":
    sys.exit(main())
