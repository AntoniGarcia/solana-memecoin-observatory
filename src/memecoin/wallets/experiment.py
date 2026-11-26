"""Motor de simulación contrafactual sobre la bonding curve de Pump.fun y salidas dinámicas.

Corrige tres sesgos críticos de v1 manteniendo la disciplina conservadora:
1. Redención AMM contrafactual exacta (`(v_sol * tokens) // (v_tok - tokens)`): evita marcar como
   `open_unobservable` las curvas donde otros participantes salieron pero nuestro SOL simulado
   permanece respaldado sobre el piso virtual de 30 SOL.
2. Liberación de plaza al expirar la ventana máxima de observación: una posición sin salida
   observable conserva su pérdida comprometida (`cash` no recupera nada y `pnl_lower_bound_sol`
   descuenta `-cost`), pero libera su plaza activa tras `hold_s + latency_s + max_quote_wait_s`
   para no paralizar la cartera durante semanas.
3. Soporte explícito (opt-in en `PaperPolicy.v2_dynamic()`) de gestión intraposición en checkpoints
   observados (`50% @ 2x + trailing -20% + stop-loss -35%`) y valoración conservadora de
   migraciones/graduaciones cuando están habilitadas o disponen de cotización de mercado.
"""

from __future__ import annotations

import bisect
import hashlib
import heapq
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from itertools import pairwise

from ..filters.prefilter import CreatorTracker, PrefilterThresholds, evaluate_launch
from ..replay.source import iter_jsonl_dir
from .decode import PUMP

STANDARD_MIN_VIRTUAL_SOL = 28_000_000_000
GRADUATION_VIRTUAL_SOL = 115_000_000_000
GRADUATION_VIRTUAL_TOKENS = 279_900_000_000_000


@dataclass(frozen=True)
class PaperPolicy:
    capital_sol: float = 1.0
    position_sol: float = 0.01
    max_positions: int = 5
    hold_s: float = 900.0
    latency_s: float = 3.0
    max_quote_wait_s: float = 120.0
    max_signal_age_s: float = 1800.0
    fee_bps: int = 125
    network_fee_lamports: int = 5000
    adverse_execution_bps: int = 100
    stop_loss_bps: int | None = None
    take_profit_2x_pct: float = 0.0
    trailing_stop_bps: int = 2000
    allow_graduation_exit: bool = False
    graduation_haircut_bps: int = 500

    def __post_init__(self):
        if not 0 < self.position_sol <= self.capital_sol or self.max_positions < 1:
            raise ValueError("capital o tamaño inválido")
        if min(self.hold_s, self.max_quote_wait_s, self.max_signal_age_s) <= 0:
            raise ValueError("horizontes deben ser positivos")
        if self.latency_s < 0 or self.network_fee_lamports < 0:
            raise ValueError("latencia y comisión de red no pueden ser negativas")
        if not 0 <= self.fee_bps < 10000 or not 0 <= self.adverse_execution_bps < 10000:
            raise ValueError("costes en bps inválidos")
        if self.stop_loss_bps is not None and not 0 < self.stop_loss_bps < 10000:
            raise ValueError("stop_loss_bps inválido")
        if not 0.0 <= self.take_profit_2x_pct <= 1.0:
            raise ValueError("take_profit_2x_pct debe estar entre 0 y 1")
        if not 0 <= self.trailing_stop_bps < 10000 or not 0 <= self.graduation_haircut_bps < 10000:
            raise ValueError("parámetros dinámicos en bps inválidos")

    @classmethod
    def v2_dynamic(cls) -> PaperPolicy:
        """Política recomendada por ARQUITECTURA.md §8.2: 50% @ 2x + trailing 20% + SL -35%."""
        return cls(
            hold_s=900.0,
            latency_s=3.0,
            max_quote_wait_s=120.0,
            fee_bps=125,
            network_fee_lamports=5000,
            adverse_execution_bps=100,
            stop_loss_bps=3500,
            take_profit_2x_pct=0.5,
            trailing_stop_bps=2000,
            allow_graduation_exit=True,
            graduation_haircut_bps=500,
        )


def _reserves(event: dict, *, allow_zero_real_sol: bool = False) -> tuple | None:
    if (
        not event.get("price_ok")
        or event.get("curve_complete")
        or event.get("slot") is None
        or event.get("curve_owner") != PUMP
        or event.get("curve_quote_currency") != "SOL"
        or event.get("is_mayhem_mode") is True
    ):
        return None
    try:
        v_tok = int(event["curve_virtual_token_reserves"])
        v_sol = int(event["curve_virtual_sol_reserves"])
        r_tok = int(event["curve_real_token_reserves"])
        r_sol = int(event["curve_real_sol_reserves"])
    except (KeyError, TypeError, ValueError):
        return None
    if v_tok <= 0 or v_sol < STANDARD_MIN_VIRTUAL_SOL or r_tok <= 0:
        return None
    if r_sol < 0 or (not allow_zero_real_sol and r_sol <= 0):
        return None
    return (v_tok, v_sol, r_tok, r_sol)


def _buy(event: dict, budget: int, policy: PaperPolicy) -> int | None:
    values = _reserves(event, allow_zero_real_sol=False)
    if values is None:
        return None
    tokens, sol, available, _ = values
    fee = policy.fee_bps + (event.get("curve_creator_fee_bps") or 0)
    if not 0 <= fee < 10000:
        return None
    net = budget - (budget * fee + 9999) // 10000
    output = tokens * net // (sol + net)
    output = output * (10000 - policy.adverse_execution_bps) // 10000
    return output if 0 < output <= available else None


def _sell(event: dict, tokens: int, policy: PaperPolicy) -> int | None:
    values = _reserves(event, allow_zero_real_sol=True)
    if values is None:
        return None
    virtual_tokens, sol, _, _ = values
    if tokens <= 0 or virtual_tokens <= tokens:
        return None
    # Redención contrafactual exacta: nuestros tokens estaban fuera de la curva (v_tok - tokens)
    # y al venderlos la curva regresa al estado observado `virtual_tokens`.
    gross = (sol * tokens) // (virtual_tokens - tokens)
    fee = policy.fee_bps + (event.get("curve_creator_fee_bps") or 0)
    if not 0 <= fee < 10000:
        return None
    net = gross - (gross * fee + 9999) // 10000
    proceeds = net * (10000 - policy.adverse_execution_bps) // 10000 - policy.network_fee_lamports
    return max(0, proceeds)


def _graduation_sell(tokens: int, policy: PaperPolicy) -> int:
    if tokens <= 0:
        return 0
    gross = (GRADUATION_VIRTUAL_SOL * tokens) // max(1, GRADUATION_VIRTUAL_TOKENS - tokens)
    proceeds = (
        gross * (10000 - policy.graduation_haircut_bps) // 10000 - policy.network_fee_lamports
    )
    return max(0, proceeds)


def _evaluate_exit(
    mint: str,
    entry_time: float,
    entry_slot: int,
    tokens: int,
    cost: int,
    rows: list[tuple[float, dict]],
    row_times: list[float],
    end: float,
    policy: PaperPolicy,
    migration_at: float | None = None,
) -> tuple[float | None, int | None, int | None, str]:
    """Evalúa la salida de una posición devolviendo `(exit_at, exit_slot, proceeds, reason)`."""
    dynamic = (
        policy.stop_loss_bps is not None
        or policy.take_profit_2x_pct > 0.0
        or policy.allow_graduation_exit
    )
    target_exit = entry_time + policy.hold_s + policy.latency_s
    max_exit = min(end, target_exit + policy.max_quote_wait_s)

    if not dynamic:
        idx = bisect.bisect_left(row_times, target_exit)
        if idx == len(rows) or rows[idx][0] > max_exit:
            return None, None, None, "open_unobservable"
        exit_obs = rows[idx]
        if (exit_obs[1].get("slot") or 0) < entry_slot:
            return None, None, None, "open_unobservable"
        proceeds = _sell(exit_obs[1], tokens, policy)
        if proceeds is None:
            return None, None, None, "open_unobservable"
        return exit_obs[0], exit_obs[1]["slot"], proceeds, "horizon_exit"

    # Modo dinámico v2: recorre observaciones posteriores a `entry_time + latency_s`
    start_idx = bisect.bisect_left(row_times, entry_time + policy.latency_s)
    rem_tokens = tokens
    realized = 0
    tp_hit = False
    peak_eq = cost

    for idx in range(start_idx, len(rows)):
        obs_t, obs_ev = rows[idx]
        if obs_t > max_exit:
            break
        if (
            policy.allow_graduation_exit
            and migration_at is not None
            and entry_time < migration_at <= obs_t
        ):
            realized += _graduation_sell(rem_tokens, policy)
            return migration_at, obs_ev.get("slot") or entry_slot, realized, "graduated_migration"
        if obs_ev.get("curve_complete") and policy.allow_graduation_exit:
            realized += _graduation_sell(rem_tokens, policy)
            return obs_t, obs_ev.get("slot") or entry_slot, realized, "graduated_curve"
        if (obs_ev.get("slot") or 0) < entry_slot:
            continue
        mark = _sell(obs_ev, rem_tokens, policy)
        if mark is None:
            if obs_t >= target_exit:
                return None, None, None, "open_unobservable"
            continue

        eq = realized + mark
        peak_eq = max(peak_eq, eq)

        if not tp_hit and policy.take_profit_2x_pct > 0.0 and eq >= 2 * cost:
            sold = max(1, int(rem_tokens * policy.take_profit_2x_pct))
            if sold >= rem_tokens:
                return obs_t, obs_ev["slot"], eq, "take_profit_2x"
            part = _sell(obs_ev, sold, policy)
            if part is not None:
                realized += part
                rem_tokens -= sold
                tp_hit = True
        elif tp_hit and eq <= peak_eq * (10000 - policy.trailing_stop_bps) // 10000:
            return obs_t, obs_ev["slot"], eq, "trailing_stop"
        elif (
            not tp_hit
            and policy.stop_loss_bps is not None
            and eq <= cost * (10000 - policy.stop_loss_bps) // 10000
        ):
            return obs_t, obs_ev["slot"], eq, "stop_loss"

        if obs_t >= target_exit:
            return (
                obs_t,
                obs_ev["slot"],
                realized + (_sell(obs_ev, rem_tokens, policy) or 0),
                "horizon_exit",
            )

    if (
        policy.allow_graduation_exit
        and migration_at is not None
        and entry_time < migration_at <= max_exit
    ):
        realized += _graduation_sell(rem_tokens, policy)
        return migration_at, entry_slot, realized, "graduated_migration"

    return None, None, None, "open_unobservable"


def simulate(
    signals: dict,
    prices: dict,
    end: float,
    policy: PaperPolicy,
    *,
    migrations: dict[str, float] | None = None,
) -> dict:
    skipped = Counter()
    orders = []
    times = {mint: [item[0] for item in rows] for mint, rows in prices.items()}
    migrations = migrations or {}

    def quote(mint, after):
        index = bisect.bisect_left(times.get(mint, []), after)
        rows = prices.get(mint, [])
        if index == len(rows):
            return None
        observation = rows[index]
        if observation[0] > min(end, after + policy.max_quote_wait_s):
            return None
        return observation

    for mint, signal in sorted(signals.items()):
        entry = quote(mint, signal + policy.latency_s)
        if entry is None:
            skipped["no_entry_observation"] += 1
        else:
            orders.append((entry[0], mint, signal, entry[1]))
    budget = int(policy.position_sol * 1e9)
    cost = budget + policy.network_fee_lamports
    cash = int(policy.capital_sol * 1e9)
    exits = []
    trades = []
    open_cost = 0
    realised = 0
    active = 0
    for entry_time, mint, signal, entry in sorted(orders):
        while exits and exits[0][0] <= entry_time:
            _, proceeds, pnl = heapq.heappop(exits)
            cash += proceeds
            realised += pnl
            active -= 1
        if cash < cost or active >= policy.max_positions:
            skipped["capital_or_position_limit"] += 1
            continue
        if mint in migrations and migrations[mint] <= entry_time:
            skipped["entry_market_unusable"] += 1
            continue
        tokens = _buy(entry, budget, policy)
        if tokens is None:
            skipped["entry_market_unusable"] += 1
            continue
        cash -= cost
        active += 1
        exit_at, exit_slot, proceeds, exit_reason = _evaluate_exit(
            mint=mint,
            entry_time=entry_time,
            entry_slot=entry["slot"],
            tokens=tokens,
            cost=cost,
            rows=prices.get(mint, []),
            row_times=times.get(mint, []),
            end=end,
            policy=policy,
            migration_at=migrations.get(mint),
        )
        trade = {
            "mint": mint,
            "signal_at": signal,
            "entry_at": entry_time,
            "entry_slot": entry["slot"],
            "cost_sol": cost / 1e9,
            "entry_delay_s": entry_time - signal,
            "status": "open_unobservable",
        }
        if proceeds is None:
            open_cost += cost
            # Liberar la plaza una vez expirada su ventana máxima de observación sin devolver
            # efectivo (`proceeds = 0`), evitando que 5 ausencias congelen semanas enteras.
            release_at = min(
                end, entry_time + policy.hold_s + policy.latency_s + policy.max_quote_wait_s
            )
            heapq.heappush(exits, (release_at, 0, 0))
        else:
            pnl = proceeds - cost
            heapq.heappush(exits, (exit_at, proceeds, pnl))
            trade.update(
                status="closed",
                exit_at=exit_at,
                exit_slot=exit_slot,
                exit_reason=exit_reason,
                net_pnl_sol=pnl / 1e9,
            )
        trades.append(trade)
    while exits:
        _, proceeds, pnl = heapq.heappop(exits)
        cash += proceeds
        realised += pnl
    closed = [trade for trade in trades if trade["status"] == "closed"]
    return {
        "signals": len(signals),
        "entries": len(trades),
        "closed": len(closed),
        "open_unobservable": len(trades) - len(closed),
        "skipped": dict(skipped),
        "realised_net_sol": realised / 1e9,
        "pnl_lower_bound_sol": (realised - open_cost) / 1e9,
        "cash_sol": cash / 1e9,
        "trades": trades,
        "status": "exploratory_only" if closed else "insufficient_data",
    }


def compare(
    raw_dir,
    wallet_events: list[dict],
    cohort: dict | None,
    start: float,
    end: float,
    policy: PaperPolicy | None = None,
    *,
    filters_only: bool = False,
    news_events: list[dict] | None = None,
    event_source=None,
) -> dict:
    policy = policy or PaperPolicy()
    if end <= start or (
        not filters_only and (cohort is None or start < cohort["evaluation_not_before"])
    ):
        raise ValueError(
            "la evaluación debe ser posterior a la selección y tener duración positiva"
        )
    selected = set() if filters_only else {row["wallet"] for row in cohort["wallets"]}
    if not selected and not filters_only:
        raise ValueError("cohorte vacía")
    known = set()
    mayhem_mints = set()
    migrations: dict[str, float] = {}
    creator_tracker = CreatorTracker()
    prefilter_th = PrefilterThresholds()
    prefilter_pass: set[str] = set()
    proven_creators: set[str] = set()
    prices = defaultdict(list)
    timeline = []
    fingerprint = hashlib.sha256()
    coverage_events = []
    event_counts, news_counts = Counter(), Counter()
    last_metadata, last_screening = {}, {}
    launches, observed_times = set(), []
    launch_counts = Counter()
    launch_runs = defaultdict(set)
    for event in iter_jsonl_dir(raw_dir) if event_source is None else event_source:
        timestamp = event.get("t_wall_ns", 0) / 1e9
        mint = event.get("mint")
        kind = event.get("event_type")
        if kind == "token_launch" and mint and timestamp <= end:
            known.add(mint)
            prior_l, prior_g = creator_tracker.record_launch(mint, event.get("creator"))
            pf = evaluate_launch(
                event, prefilter_th, prior_launches=prior_l, prior_graduations=prior_g
            )
            if pf.is_mayhem_mode or event.get("is_mayhem_mode") is True:
                mayhem_mints.add(mint)
            if (event.get("prefilter_decision") or pf.decision) == "PASS":
                prefilter_pass.add(mint)
            if event.get("proven_creator") or pf.proven_creator:
                proven_creators.add(mint)
            fingerprint.update(json.dumps(event, sort_keys=True).encode())
        elif kind == "token_migration" and mint and timestamp <= end:
            creator_tracker.record_migration(mint)
            migrations.setdefault(mint, timestamp)
        if start <= timestamp <= end:
            observed_times.append(timestamp)
            event_counts[kind] += 1
            if mint:
                if kind == "token_launch":
                    launches.add(mint)
                    launch_counts[mint] += 1
                    launch_runs[mint].add(event.get("run_id"))
                if "metadata_decision" in event:
                    if timestamp >= last_metadata.get(mint, (-1, {}))[0]:
                        last_metadata[mint] = (timestamp, event)
                if "rules_decision" in event:
                    if timestamp >= last_screening.get(mint, (-1, {}))[0]:
                        last_screening[mint] = (timestamp, event)
        if start <= timestamp <= end and kind in {"run_start", "connection_gap", "queue_drop"}:
            coverage_events.append({"at": timestamp, "type": kind, "gap_ms": event.get("gap_ms")})
            fingerprint.update(json.dumps(event, sort_keys=True).encode())
        if not mint or not start <= timestamp <= end:
            continue
        if kind == "token_price":
            if mint in mayhem_mints and "is_mayhem_mode" not in event:
                event = event | {"is_mayhem_mode": True}
            prices[mint].append((timestamp, event))
        elif kind in {"token_launch", "token_metadata", "token_screening"}:
            timeline.append((timestamp, 0, mint, event))
        else:
            continue
        fingerprint.update(json.dumps(event, sort_keys=True).encode())
    for event in wallet_events:
        observed = event["observed_at"]
        block_time = event.get("block_time")
        if (
            event["wallet"] not in selected
            or event["action"] != "BUY"
            or event.get("mint") not in known
            or block_time is None
            or not start <= block_time <= observed <= end
            or observed - block_time > policy.max_signal_age_s
        ):
            continue
        timeline.append((observed, 1, event["mint"], event))
        fingerprint.update(json.dumps(event, sort_keys=True).encode())
    for rows in prices.values():
        rows.sort(key=lambda row: (row[0], row[1].get("slot") or 0))
    signals = {"filters": {}} if filters_only else {"filters": {}, "wallets": {}, "combined": {}}
    signals_v2: dict[str, dict[str, float]] = {"selective_v2": {}}
    if news_events is not None:
        signals["filters_news"] = {}
        for event in news_events:
            observed, published = event.get("observed_at"), event.get("published_at")
            if observed is None or not start <= observed <= end:
                continue
            news_counts["observed"] += 1
            reason = (
                "promotion"
                if event.get("promotion")
                else "no_explicit_contract"
                if event.get("link_status") != "explicit_contract"
                else "unknown_launch"
                if event.get("mint") not in known
                else "missing_publication_date"
                if published is None
                else "invalid_publication_age"
                if not 0 <= observed - published <= 86400
                else "eligible"
            )
            news_counts[reason] += 1
            if reason != "eligible":
                continue
            timeline.append((observed, 2, event["mint"], event))
            fingerprint.update(json.dumps(event, sort_keys=True).encode())
    metadata, screening, wallet_buys, news = {}, {}, {}, {}
    ambiguous_mints = {mint for mint, count in launch_counts.items() if count > 1}
    for timestamp, kind, mint, event in sorted(timeline, key=lambda row: row[:3]):
        if mint in ambiguous_mints:
            continue
        if kind == 1:
            signals["wallets"].setdefault(mint, timestamp)
            wallet_buys[mint] = timestamp
        elif kind == 2:
            news[mint] = timestamp
        else:
            if "metadata_decision" in event:
                metadata[mint] = event["metadata_decision"]
            if "rules_decision" in event:
                screening[mint] = event["rules_decision"]
        passes = metadata.get(mint) == "PASS" and screening.get(mint) == "PASS"
        if passes:
            signals["filters"].setdefault(mint, timestamp)
            if mint in wallet_buys and timestamp - wallet_buys[mint] <= policy.max_signal_age_s:
                signals["combined"].setdefault(mint, timestamp)
            if mint in news and timestamp - news[mint] <= 86400:
                signals["filters_news"].setdefault(mint, timestamp)
        # Brazo v2 selectivo: prefiltro sano + (Telegram o creador probado) + sin rechazo on-chain
        if (
            mint in prefilter_pass
            and mint not in mayhem_mints
            and (metadata.get(mint) == "PASS" or mint in proven_creators)
            and screening.get(mint) not in {"FAIL"}
        ):
            signals_v2["selective_v2"].setdefault(mint, timestamp)
    boundaries = [start, *sorted(set(observed_times)), end]
    diagnostics = {
        "event_counts": dict(event_counts),
        "launched_tokens": len(launches),
        "prefilter_passed_known": len(prefilter_pass & launches),
        "mayhem_launches_in_window": len(mayhem_mints & launches),
        "repeated_launch_observations": sum(count - 1 for count in launch_counts.values()),
        "ambiguous_repeated_mints": len(ambiguous_mints),
        "repeated_launches_across_runs_or_unknown": sum(
            len(launch_runs[mint]) > 1 or None in launch_runs[mint] for mint in ambiguous_mints
        ),
        "launched_without_screening_in_window": len(launches - last_screening.keys()),
        "news": dict(news_counts),
        "largest_event_silence_s": max(b - a for a, b in pairwise(boundaries)),
        "decision_counts_use": "latest per mint within window; overlapping diagnostic groups",
    }
    for name, records, decision_key, reasons_key in (
        ("metadata", last_metadata, "metadata_decision", "metadata_reasons"),
        ("screening", last_screening, "rules_decision", "rules_reasons"),
    ):
        diagnostics[name] = {
            "decisions": dict(Counter(e[decision_key] for _, e in records.values())),
            "reasons": dict(
                Counter(r for _, e in records.values() for r in e.get(reasons_key, []))
            ),
        }
    v2_policy = PaperPolicy.v2_dynamic()
    return {
        "experiment_version": "filters-news-v2" if filters_only else "wallets-fixed-horizon-v2",
        "cohort": None if filters_only else cohort["name"],
        "cohort_snapshot": None if filters_only else cohort,
        "start": start,
        "end": end,
        "policy": asdict(policy),
        "policy_v2": asdict(v2_policy),
        "input_sha256": fingerprint.hexdigest(),
        "coverage_events": coverage_events,
        "diagnostics": diagnostics,
        "news_policy": "explicit contract; non-promotional; <=24h old at first observation",
        "filter_definition": "metadata PASS and screening PASS, both already observed",
        "scope": "captured launches; verified SOL bonding curve; counterfactual AMM redemption",
        "limitations": [
            "modeled execution, not real fills",
            "unobservable exits valued at zero",
            "graduation exits use conservative completion haircut in v2",
            "no statistical profitability certification",
            "absence of recorded gaps does not certify continuous coverage",
        ],
        "arms": {
            name: simulate(arm, prices, end, policy, migrations=migrations)
            for name, arm in signals.items()
        },
        "arms_v2": {
            name: simulate(arm, prices, end, v2_policy, migrations=migrations)
            for name, arm in signals_v2.items()
        },
    }
