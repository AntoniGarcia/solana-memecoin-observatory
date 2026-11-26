"""CLI de investigación: descubrir → capturar → evaluar → congelar → comparar."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from ..config import load_config, load_env_file
from ..rpc.client import SolanaRpcClient
from ..rpc.persistent import accountant_from_config
from .experiment import PaperPolicy, compare
from .monitor import RunCreditLimit, collect_once, discover, sample_launches
from .ranking import freeze_cohort, rank_wallets
from .store import ResearchStore


def timestamp(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


async def online(args, cfg, store) -> dict:
    accountant = await asyncio.to_thread(accountant_from_config, cfg.rpc)
    pacing = {}
    if args.command == "watch":
        pacing = await asyncio.to_thread(
            accountant.wallet_cycle_budget, cfg.wallets.poll_interval_s, args.max_credits
        )
        if pacing["cycle_credit_limit"] == 0:
            return {"status": "budget_wait", "completed": 0, "errors": 0} | pacing
    budget = RunCreditLimit(accountant, pacing.get("cycle_credit_limit", args.max_credits))
    # Listener <=8 RPS + este proceso <=1 RPS. Una instancia del CLI a la vez.
    async with SolanaRpcClient(
        url=cfg.rpc.url,
        rate_rps=1,
        accountant=budget,
        timeout_s=cfg.rpc.timeout_s,
        max_retries=cfg.rpc.max_retries,
    ) as rpc:
        if args.command == "discover":
            launches = await asyncio.to_thread(
                sample_launches,
                cfg.storage.raw_dir,
                args.tokens,
                args.seed,
            )
            result = await discover(rpc, store, cfg.wallets, launches, args.wallets)
            result["sampled_tokens"] = len(launches)
            result["sample_seed"] = args.seed
            result["sampled_mints"] = [item["mint"] for item in launches]
            await asyncio.to_thread(store.save_experiment, result)
        else:
            result = await collect_once(rpc, store, cfg.wallets, force=args.force)
        return result | budget.stats() | pacing | await asyncio.to_thread(store.status)


async def watch(args, cfg, store) -> dict:
    """Cada ciclo tiene un tope, además de las cuotas SQLite diarias/mensuales."""
    cycle = 0
    from ..operations.control import atomic_json, sleep_or_stop, stopping
    from .diagnostics import diagnose

    while not stopping(args.stop_file):
        result = await online(args, cfg, store)
        cycle += 1
        await asyncio.to_thread(
            atomic_json,
            "data/operations/wallet-status.json",
            {"at": time.time(), "cycle": cycle, **result},
        )
        print(json.dumps({"cycle": cycle, "at": time.time()} | result), flush=True)
        if cycle == 1 or cycle % 6 == 0:
            diagnosis = await asyncio.to_thread(diagnose, store)
            await asyncio.to_thread(atomic_json, "data/wallets/diagnostics.json", diagnosis)
        if args.cycles and cycle >= args.cycles:
            return {"status": "watch_complete", "cycles": cycle}
        if await sleep_or_stop(cfg.wallets.poll_interval_s, args.stop_file):
            break
    return {"status": "stopped", "cycles": cycle}


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="config/default.toml")
    ap.add_argument("--env-file", help="Leer solo variables MEMECOIN__; no se evalúa código")
    ap.add_argument("--stop-file", help="Señal local de apagado ordenado")
    sub = ap.add_subparsers(dest="command", required=True)
    discovery = sub.add_parser("discover", help="Candidatos; todavía no se consideran rentables")
    discovery.add_argument("--tokens", type=int, default=20)
    discovery.add_argument("--wallets", type=int, default=10)
    discovery.add_argument("--seed", default="wallet-study-v1")
    discovery.add_argument("--max-credits", type=int, default=150)
    collect = sub.add_parser("collect", help="Un ciclo incremental de captura; reanuda pendientes")
    collect.add_argument("--max-credits", type=int, default=150)
    collect.add_argument("--force", action="store_true", help="Ignorar intervalo mínimo, no cuotas")
    watching = sub.add_parser(
        "watch", help="Captura periódica mientras el proceso permanezca activo"
    )
    watching.add_argument("--max-credits", type=int, default=150, help="Máximo por ciclo")
    watching.add_argument("--cycles", type=int, default=0, help="0 = continuo")
    watching.set_defaults(force=False)
    sub.add_parser("status", help="Estado de captura sin red")
    sub.add_parser("diagnose", help="Cobertura y causas de movimientos desconocidos, sin red")
    sub.add_parser(
        "redecode", help="Re-decodificar transacciones locales con el parser v2, sin red"
    )
    ranking = sub.add_parser("rank", help="Evaluación conservadora del historial capturado")
    ranking.add_argument("--train-until", type=timestamp)
    freeze = sub.add_parser("freeze", help="Congelar wallets aprobadas para evaluar fechas futuras")
    freeze.add_argument("--name", required=True)
    freeze.add_argument("--train-until", required=True, type=timestamp)
    freeze.add_argument("--wallets", type=int, default=10)
    for command in ("compare", "compare-filters"):
        comparison = sub.add_parser(command, help="Simulación offline")
        if command == "compare":
            comparison.add_argument("--cohort", required=True)
        else:
            comparison.add_argument(
                "--news", action="store_true", help="Añadir brazo filtros + noticias"
            )
        comparison.add_argument("--start", type=timestamp, required=command == "compare-filters")
        comparison.add_argument("--end", required=True, type=timestamp)
        comparison.add_argument("--hold-minutes", type=float, default=15)
        comparison.add_argument("--latency-s", type=float, default=3)
        comparison.add_argument("--adverse-execution-bps", type=int, default=100)
        comparison.add_argument("--fee-bps", type=int, default=125)
        comparison.add_argument("--network-fee-lamports", type=int, default=5000)
        comparison.add_argument(
            "--output",
            default="data/wallets/comparison.json"
            if command == "compare"
            else "data/wallets/compare-filters.json",
        )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.env_file:
            load_env_file(args.env_file)
        cfg = load_config(args.config)
        store = ResearchStore(cfg.wallets.state_path)
        if args.command in {"discover", "collect", "watch"}:
            if args.command == "discover" and not 1 <= args.tokens <= 100:
                raise ValueError("tokens debe estar entre 1 y 100")
            from .lock import collector_lock

            if args.command == "watch" and args.cycles < 0:
                raise ValueError("cycles no puede ser negativo")
            with collector_lock(cfg.wallets.state_path):
                operation = watch if args.command == "watch" else online
                result = asyncio.run(operation(args, cfg, store))
        elif args.command == "status":
            result = store.status() | {"details": store.wallets()}
        elif args.command == "diagnose":
            from .diagnostics import diagnose

            result = diagnose(store)
        elif args.command == "redecode":
            from .lock import collector_lock

            with collector_lock(cfg.wallets.state_path):
                result = store.redecode_all()
        elif args.command == "rank":
            completed = [
                wallet["state"].get("last_scan_completed_at", 0) for wallet in store.wallets()
            ]
            cutoff = args.train_until or (
                min(completed) if completed and min(completed) else time.time()
            )
            result = {"ranking": rank_wallets(store, cutoff)}
        elif args.command == "freeze":
            result = freeze_cohort(store, args.name, args.train_until, args.wallets)
        else:
            filters_only = args.command == "compare-filters"
            cohort = None if filters_only else store.cohort(args.cohort)
            news_events = None
            if filters_only and args.news:
                from ..news.store import NewsStore

                news_events = NewsStore(cfg.news.state_path).events()
            if args.end > time.time():
                raise ValueError("el periodo de evaluación no puede terminar en el futuro")
            policy = PaperPolicy(
                hold_s=args.hold_minutes * 60,
                latency_s=args.latency_s,
                adverse_execution_bps=args.adverse_execution_bps,
                fee_bps=args.fee_bps,
                network_fee_lamports=args.network_fee_lamports,
            )
            result = compare(
                cfg.storage.raw_dir,
                [] if filters_only else store.events(),
                cohort,
                args.start if args.start is not None else cohort["evaluation_not_before"],
                args.end,
                policy,
                filters_only=filters_only,
                news_events=news_events,
            )
            store.save_experiment(result)
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Las excepciones HTTP pueden incluir la URL con API key. Nunca imprimir str(exc).
        print(
            json.dumps(
                {
                    "status": "error",
                    "type": type(exc).__name__,
                    "detail": str(exc)
                    if isinstance(exc, ValueError)
                    else "falló la operación; revisar configuración, red o estado local",
                }
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
