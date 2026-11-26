"""Descubrimiento y captura incremental con trabajo y gasto acotados."""

from __future__ import annotations

import asyncio
import hashlib
import heapq
import time

from ..replay.source import iter_jsonl_dir
from ..rpc.credits import BudgetExceeded
from .decode import decode_transaction, signers


class RunCreditLimit:
    """El límite de una ejecución también cuenta reintentos HTTP."""

    def __init__(self, accountant, limit: int):
        if limit < 1:
            raise ValueError("max-credits debe ser positivo")
        self.accountant = accountant
        self.limit = limit
        self.spent = 0
        self._lock = asyncio.Lock()

    async def charge_async(self, method: str, category: str = "wallets") -> int:
        async with self._lock:
            cost = self.accountant.cost_of(method)
            if self.spent + cost > self.limit:
                raise BudgetExceeded("límite de créditos de esta ejecución")
            await self.accountant.charge_async(method, category=category)
            self.spent += cost
            return cost

    def stats(self):
        return self.accountant.stats() | {"run_credits_spent": self.spent}


def sample_launches(raw_dir, count: int, seed: str) -> list[dict]:
    """Muestra reproducible de lanzamientos; nunca selecciona por graduación."""
    heap = []
    seen = set()
    for event in iter_jsonl_dir(raw_dir):
        if event.get("event_type") != "token_launch":
            continue
        mint = event.get("mint")
        curve = (event.get("raw") or {}).get("bondingCurveKey")
        if not mint or not curve or mint in seen:
            continue
        seen.add(mint)
        value = int.from_bytes(hashlib.blake2b(f"{seed}:{mint}".encode(), digest_size=8).digest())
        item = (-value, mint, curve, event.get("creator") or "")
        if len(heap) < count:
            heapq.heappush(heap, item)
        elif item > heap[0]:
            heapq.heapreplace(heap, item)
    return [
        {"mint": mint, "curve": curve, "creator": creator}
        for _, mint, curve, creator in sorted(heap, reverse=True)
    ]


async def discover(rpc, store, cfg, launches: list[dict], target: int = 10) -> dict:
    if not 1 <= target <= cfg.max_wallets:
        raise ValueError("número de candidatos fuera del límite configurado")
    added = 0
    errors = 0
    for launch in launches:
        if len(await asyncio.to_thread(store.wallets)) >= target:
            break
        try:
            signatures = await rpc.get_signatures_for_address(launch["curve"], limit=20)
            # Cinco transacciones por token como máximo; la muestra no es exhaustiva.
            for item in signatures[:5]:
                if item.get("err") is not None:
                    continue
                tx = await rpc.get_transaction(item["signature"])
                if not tx:
                    continue
                for wallet in signers(tx):
                    if wallet == launch["creator"]:
                        continue
                    event = decode_transaction(tx, wallet, item["signature"], time.time())
                    if event["action"] not in {"BUY", "SELL"} or event["mint"] != launch["mint"]:
                        continue
                    # Evitar inscribir bots MEV/HFT (>100 firmas en <10 min) cuyo historial
                    # saturaría toda la cuota diaria sin poder replicarse por polling.
                    probe = await rpc.get_signatures_for_address(wallet, limit=100)
                    if (
                        len(probe) >= 100
                        and probe[0].get("blockTime")
                        and probe[-1].get("blockTime")
                        and (probe[0]["blockTime"] - probe[-1]["blockTime"]) < 600
                    ):
                        continue
                    inserted = await asyncio.to_thread(
                        store.add_wallet,
                        wallet,
                        f"sampled_token:{launch['mint']}",
                        cfg.history_days,
                        target,
                    )
                    added += int(inserted)
        except BudgetExceeded:
            return {"added": added, "errors": errors, "status": "budget_limit"}
        except Exception:
            # No imprime URLs/secretos contenidos en excepciones HTTP.
            errors += 1
    return {"added": added, "errors": errors, "status": "candidates_only"}


async def scan_wallet(rpc, store, cfg, wallet: dict) -> None:
    state = dict(wallet["state"])
    for _ in range(cfg.pages_per_cycle):
        page = await rpc.get_signatures_for_address(
            wallet["address"],
            limit=cfg.page_size,
            before=state.get("before"),
            until=state.get("cursor"),
        )
        now = time.time()
        if page and not state.get("head"):
            state["head"] = page[0]["signature"]
        # blockTime puede ser null: conservar la transacción y no inventar su fecha.
        kept = [
            item
            for item in page
            if item.get("blockTime") is None or item["blockTime"] >= wallet["history_start"]
        ]
        done = len(page) < cfg.page_size or len(kept) < len(page)
        if done:
            state["cursor"] = state.get("head") or state.get("cursor")
            state.pop("head", None)
            state.pop("before", None)
            state["history_complete"] = True
            state["last_scan_completed_at"] = now
        elif page:
            before = page[-1]["signature"]
            if before == state.get("before"):
                raise ValueError("RPC repitió página: cursor sin avance")
            state["before"] = before
        await asyncio.to_thread(store.save_page, wallet["address"], kept, state, now)
        if done:
            return


async def collect_once(rpc, store, cfg, *, force: bool = False) -> dict:
    errors = 0
    completed = 0
    try:
        state = await asyncio.to_thread(store.status)
        # Descargar primero lo ya encolado: el historial no puede crecer indefinidamente
        # porque obtener firmas sea más barato que resolver todas sus transacciones.
        backlog = state["transactions"].get("pending", 0)
        wallets = (
            await asyncio.to_thread(store.wallets)
            if backlog < 2 * cfg.transactions_per_cycle
            else []
        )
        for wallet in wallets:
            if not force and time.time() - wallet["last_polled"] < cfg.poll_interval_s:
                continue
            try:
                await scan_wallet(rpc, store, cfg, wallet)
            except BudgetExceeded:
                raise
            except Exception:
                errors += 1
        pending = await asyncio.to_thread(
            store.pending, cfg.transactions_per_cycle, cfg.max_attempts
        )
        for row in pending:
            try:
                tx = await rpc.get_transaction(row["signature"])
                if tx is None:
                    await asyncio.to_thread(
                        store.failed_attempt,
                        row["wallet"],
                        row["signature"],
                        cfg.max_attempts,
                    )
                    continue
                event = decode_transaction(tx, row["wallet"], row["signature"], time.time())
                await asyncio.to_thread(
                    store.save_transaction,
                    row["wallet"],
                    row["signature"],
                    tx,
                    event,
                )
                completed += 1
            except BudgetExceeded:
                raise
            except Exception:
                errors += 1
                await asyncio.to_thread(
                    store.failed_attempt,
                    row["wallet"],
                    row["signature"],
                    cfg.max_attempts,
                )
    except BudgetExceeded:
        return {"status": "budget_limit", "completed": completed, "errors": errors}
    return {"status": "cycle_complete", "completed": completed, "errors": errors}
