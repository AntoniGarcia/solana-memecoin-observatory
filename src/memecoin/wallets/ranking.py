"""Contabilidad conservadora por mint y selección anterior al periodo de prueba."""

from __future__ import annotations

import statistics
import time
from collections import defaultdict
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class SelectionPolicy:
    min_round_trips: int = 20
    min_positive_weeks: int = 2
    min_median_hold_s: float = 300
    max_unknown_ratio: float = 0.15
    max_unavailable_ratio: float = 0.05


def score_wallet(events: list[dict], policy: SelectionPolicy | None = None) -> dict:
    policy = policy or SelectionPolicy()
    inventory: dict[str, dict] = {}
    contaminated: set[str] = set()
    contaminated_loss_lamports = 0
    profits = []
    holds = []
    weeks = defaultdict(float)
    unknown = 0
    transfers = 0
    failed_fees = 0
    recognized_swaps = 0

    def _contaminate_mint(m: str | None) -> None:
        nonlocal contaminated_loss_lamports
        if not m:
            return
        contaminated.add(m)
        pos = inventory.pop(m, None)
        if pos is not None:
            # Si había capital invertido en ese mint antes de volverse ambiguo o transferirse,
            # penalizar su coste neto pendiente como pérdida conservadora.
            contaminated_loss_lamports += max(0, -pos["cash"])

    for event in sorted(events, key=lambda ev: (ev.get("slot") or 0, ev["signature"])):
        action = event["action"]
        mint = event.get("mint")
        timestamp = event.get("block_time")
        if action == "FAILED":
            failed_fees += event.get("fee_lamports", 0)
            continue
        if action == "OTHER":
            continue
        if action.startswith("TRANSFER") or action == "UNKNOWN" or timestamp is None:
            transfers += int(action.startswith("TRANSFER"))
            unknown += int(action == "UNKNOWN" or timestamp is None)
            for change in event.get("deltas", []):
                _contaminate_mint(change.get("mint"))
            _contaminate_mint(mint)
            continue
        if mint in contaminated:
            if action == "BUY":
                contaminated_loss_lamports += max(0, -(event.get("quote_delta_lamports") or 0))
            continue
        delta = event["token_delta_raw"]
        cash = event["quote_delta_lamports"]
        if action == "BUY":
            recognized_swaps += 1
            position = inventory.setdefault(
                mint,
                {"tokens": 0, "cost": 0, "cash": 0, "start": timestamp},
            )
            position["tokens"] += delta
            position["cost"] -= cash
            position["cash"] += cash
        elif action == "SELL":
            position = inventory.get(mint)
            if not position or position["tokens"] < -delta:
                _contaminate_mint(mint)
                unknown += 1
                continue
            recognized_swaps += 1
            position["tokens"] += delta
            position["cash"] += cash
            if position["tokens"] == 0:
                profit = position["cash"] / 1e9
                profits.append(profit)
                holds.append(timestamp - position["start"])
                weeks[time.strftime("%G-W%V", time.gmtime(timestamp))] += profit
                del inventory[mint]
    realised = sum(profits) - failed_fees / 1e9
    # Valorar inventario abierto y mints contaminados con coste previo a cero (cota conservadora).
    open_loss = (
        sum(max(0, -p["cash"]) for p in inventory.values()) + contaminated_loss_lamports
    ) / 1e9
    positive_weeks = sum(value > 0 for value in weeks.values())
    median_hold = statistics.median(holds) if holds else None
    without_best = realised - max([0.0, *profits]) - open_loss
    unknown_ratio = unknown / max(1, recognized_swaps + unknown)
    reasons = []
    if len(profits) < policy.min_round_trips:
        reasons.append("insufficient_round_trips")
    if positive_weeks < policy.min_positive_weeks:
        reasons.append("insufficient_positive_weeks")
    if median_hold is None or median_hold < policy.min_median_hold_s:
        reasons.append("holding_too_short_or_unknown")
    if realised - open_loss <= 0 or without_best <= 0:
        reasons.append("net_result_not_robust")
    if unknown_ratio > policy.max_unknown_ratio:
        reasons.append("ambiguous_inventory_or_history")
    return {
        "eligible": not reasons,
        "reasons": reasons,
        "round_trips": len(profits),
        "realised_net_sol": round(realised, 9),
        "open_loss_bound_sol": round(open_loss, 9),
        "net_without_best_lower_bound_sol": round(without_best, 9),
        "median_hold_s": median_hold,
        "positive_weeks": positive_weeks,
        "unknown_events": unknown,
        "unknown_ratio": round(unknown_ratio, 4),
        "transfers": transfers,
        "contaminated_mints": len(contaminated),
        "open_positions": len(inventory),
    }


def rank_wallets(store, cutoff: float, policy: SelectionPolicy | None = None) -> list[dict]:
    policy = policy or SelectionPolicy()
    rows = []
    for wallet in store.wallets():
        addr = wallet["address"]
        events = [
            event
            for event in store.events(addr)
            if event.get("block_time") is None or event["block_time"] < cutoff
        ]
        row = score_wallet(events, policy)
        row.update(wallet=addr, source=wallet["source"], train_until=cutoff)
        if not wallet["state"].get("history_complete") or wallet["state"].get("before"):
            row["reasons"].append("history_scan_incomplete")
        tx_counts = (
            store.wallet_tx_counts(addr)
            if hasattr(store, "wallet_tx_counts")
            else {"pending": store.missing(addr), "unavailable": 0, "complete": len(events)}
        )
        pending = tx_counts.get("pending", 0)
        unavailable = tx_counts.get("unavailable", 0)
        total_tx = max(1, sum(tx_counts.values()))
        if pending > 0 or (unavailable / total_tx) > policy.max_unavailable_ratio:
            row["reasons"].append("missing_transactions")
        if cutoff < wallet["history_start"]:
            row["reasons"].append("training_window_unavailable")
        if cutoff > wallet["state"].get("last_scan_completed_at", 0):
            row["reasons"].append("training_not_fully_scanned")
        row["eligible"] = not row["reasons"]
        rows.append(row)
    return sorted(
        rows,
        key=lambda r: (-int(r["eligible"]), -r["net_without_best_lower_bound_sol"], r["wallet"]),
    )


def freeze_cohort(store, name: str, cutoff: float, maximum: int = 10) -> dict:
    now = time.time()
    if cutoff > now or not 1 <= maximum <= 20:
        raise ValueError("corte de entrenamiento futuro o tamaño inválido")
    policy = SelectionPolicy()
    selected = [row for row in rank_wallets(store, cutoff, policy) if row["eligible"]][:maximum]
    if not selected:
        raise ValueError("ninguna wallet supera la evaluación; seguir recogiendo datos")
    payload = {
        "name": name,
        "created_at": now,
        "evaluation_not_before": now,
        "train_until": cutoff,
        "selection_policy": asdict(policy),
        "wallets": selected,
    }
    store.save_cohort(name, payload)
    return payload
