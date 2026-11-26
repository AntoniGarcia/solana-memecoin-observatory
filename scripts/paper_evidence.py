"""Offline, bounded-memory replay (v2: incluye redención contrafactual y salida dinámica)."""

import argparse
import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from memecoin.filters.prefilter import CreatorTracker, PrefilterThresholds, evaluate_launch
from memecoin.screening import rules as R
from memecoin.tracking.curve import curve_provenance, parse_curve_account
from memecoin.wallets.experiment import PaperPolicy, simulate

HOUR = 3600
POLICY = PaperPolicy()
POLICY_V2 = PaperPolicy.v2_dynamic()
CONTROL_RATE = 0.0075
MINT = re.compile(rb'"mint"\s*:\s*"([^"]+)"')


def control(mint):
    raw = hashlib.blake2b(("paper-control-v1:" + mint).encode(), digest_size=8).digest()
    return int.from_bytes(raw, "big") < CONTROL_RATE * 2**64


def epoch(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp())


def lines(files):
    for path, size in files:
        with path.open("rb") as stream:
            remaining = size
            while remaining:
                line = stream.readline(remaining)
                if not line:
                    break
                remaining -= len(line)
                yield line


def _recompute_screening_v2(event: dict) -> str:
    """Evalúa screening histórico con la regla corregida sobre supply total (ADR-0003 v2)."""
    if not event.get("screening_ok"):
        return R.DECISION_UNKNOWN
    enriched = dict(event)
    if "top10_pct_total_supply" not in enriched:
        sup = enriched.get("supply") or 0
        circ = enriched.get("circulating_supply") or 0
        top10_c = enriched.get("top10_pct_by_owner")
        top1_c = enriched.get("top1_pct_by_owner")
        if sup > 0 and circ > 0 and top10_c is not None:
            ratio = circ / sup
            enriched["top10_pct_total_supply"] = round(top10_c * ratio, 6)
            if top1_c is not None:
                enriched["top1_pct_total_supply"] = round(top1_c * ratio, 6)
    return R.evaluate(enriched).decision


def replay(root, start, end, *, ignore_hourly_reports: bool = False):
    if end <= start or start % HOUR or end % HOUR or end > time.time():
        raise ValueError("Use complete elapsed UTC hours")
    data = root / "data"
    report_dir = data / "operations/reports"
    valid = set()
    original = Counter()
    if ignore_hourly_reports:
        valid = set(range(start, end, HOUR))
    else:
        for hour in range(start, end, HOUR):
            p = report_dir / f"filters-news-{hour}-{hour + HOUR}.json"
            if not p.exists():
                continue
            r = json.loads(p.read_text())
            if r["automatic_review"]["status"] == "exploratory_only":
                valid.add(hour)
                original.update({k: v["entries"] for k, v in r["arms"].items()})
    first = datetime.fromtimestamp(start - 86400, UTC).date().isoformat()
    last = datetime.fromtimestamp(end, UTC).date().isoformat()
    files = [
        (p, p.stat().st_size)
        for p in sorted((data / "raw").glob("*.jsonl"))
        if first <= p.stem <= last
    ]

    creator_tracker = CreatorTracker()
    prefilter_th = PrefilterThresholds()
    candidates = {}
    selective_candidates = {}
    migrations = {}
    mayhem_mints = set()

    for line in lines(files):
        if (
            b'"token_launch"' not in line
            and b'"token_migration"' not in line
            and b'"token_screening"' not in line
            and b'"token_metadata"' not in line
        ):
            continue
        e = json.loads(line)
        et = e.get("event_type")
        t = e["t_wall_ns"] / 1e9
        m = e.get("mint")
        if not m or t >= end:
            continue
        if et == "token_launch":
            pl, pg = creator_tracker.record_launch(m, e.get("creator"))
            pf = evaluate_launch(e, prefilter_th, prior_launches=pl, prior_graduations=pg)
            if pf.is_mayhem_mode:
                mayhem_mints.add(m)
            if start <= t < end and int(t // HOUR) * HOUR in valid and pf.decision == "PASS":
                selective_candidates.setdefault(m, {"launch_at": t, "proven": pf.proven_creator})
        elif et == "token_migration":
            creator_tracker.record_migration(m)
            migrations.setdefault(m, t)
        elif et == "token_metadata":
            if m in selective_candidates and e.get("metadata_decision") == "PASS":
                selective_candidates[m].setdefault("meta_pass_at", t)
        elif et == "token_screening":
            d = e["rules_decision"]
            d_v2 = _recompute_screening_v2(e)
            if m in selective_candidates:
                selective_candidates[m]["screen_v2"] = (t, d_v2)
            if start <= t < end and int(t // HOUR) * HOUR in valid and d in ("PASS", "FAIL"):
                if d == "PASS" or control(m):
                    candidates.setdefault(m, []).append((t, d))

    all_wanted = set(candidates) | {
        m
        for m, info in selective_candidates.items()
        if info.get("meta_pass_at") is not None or info.get("proven")
    }
    wanted_bytes = {m.encode() for m in all_wanted}
    events = defaultdict(list)
    for line in lines(files):
        match = MINT.search(line)
        if not match or match.group(1) not in wanted_bytes:
            continue
        e = json.loads(line)
        m = e.get("mint")
        if m not in all_wanted:
            continue
        t = e["t_wall_ns"] / 1e9
        if t < end:
            events[m].append((t, e))

    signals = {"onchain": {}, "control": {}, "selective_v2": {}}
    prices = {}
    audit = []
    exclusions = Counter()

    for m in all_wanted:
        rows = sorted(events[m], key=lambda row: (row[0], row[1].get("seq", 0)))
        launches = [(t, e) for t, e in rows if e["event_type"] == "token_launch"]
        changes = [t for t, e in rows if e["event_type"] == "token_migration"]
        if len(launches) > 1:
            changes.append(launches[1][0])
        stop = min(changes, default=float("inf"))
        quotes = []
        is_mayhem = m in mayhem_mints
        for t, e in rows:
            if e["event_type"] != "token_price":
                continue
            a = (e.get("raw") or {}).get("account")
            state, err = parse_curve_account(a) if a else (None, None)
            q = {"price_ok": False}
            if t < stop and e.get("price_ok") and not err:
                base_dict = state.to_dict() | curve_provenance(a) if state is not None else {}
                q = e | base_dict | ({"is_mayhem_mode": True} if is_mayhem else {})
                if q.get("slot") is None and e.get("slot") is not None:
                    q["slot"] = e["slot"]
            quotes.append((t, q))
        prices[m] = quotes

        screens = candidates.get(m, [])
        for arm, times in (
            ("onchain", [t for t, d in screens if d == "PASS"]),
            ("control", [t for t, d in screens] if control(m) else []),
        ):
            if not times:
                continue
            t = min(times)
            prior = [(a, e) for a, e in launches if a <= t]
            meta = [(a, e) for a, e in rows if "metadata_decision" in e]
            before = [e["metadata_decision"] for a, e in meta if a <= t]
            resolved = [
                (a, e["metadata_decision"]) for a, e in meta if e["metadata_decision"] != "UNKNOWN"
            ]
            if arm == "onchain":
                audit.append(
                    {
                        "mint": m,
                        "signal_at": t,
                        "sampled": prior[-1][1].get("metadata_sample_selected") if prior else None,
                        "metadata_at_signal": before[-1] if before else None,
                        "resolved_later": next((v for a, v in resolved if a > t), None),
                    }
                )
            if not prior or t >= stop:
                exclusions[arm + "_no_unambiguous_live_launch"] += 1
                continue
            horizon = t + 2 * (POLICY.latency_s + POLICY.max_quote_wait_s) + POLICY.hold_s
            if horizon >= end or any(
                h not in valid
                for h in range(int(t // HOUR) * HOUR, int(horizon // HOUR) * HOUR + 1, HOUR)
            ):
                exclusions[arm + "_coverage_or_right_edge"] += 1
                continue
            signals[arm][m] = t

        info = selective_candidates.get(m)
        if info and m not in mayhem_mints and len(launches) == 1:
            sig_t = info.get("meta_pass_at") or (info["launch_at"] if info.get("proven") else None)
            scr = info.get("screen_v2")
            if sig_t is not None and scr and scr[0] <= sig_t and scr[1] == "FAIL":
                sig_t = None
            if sig_t is not None and sig_t < stop:
                horizon_v2 = (
                    sig_t
                    + 2 * (POLICY_V2.latency_s + POLICY_V2.max_quote_wait_s)
                    + POLICY_V2.hold_s
                )
                if horizon_v2 < end and all(
                    h in valid
                    for h in range(
                        int(sig_t // HOUR) * HOUR, int(horizon_v2 // HOUR) * HOUR + 1, HOUR
                    )
                ):
                    signals["selective_v2"][m] = sig_t

    arms = {
        "onchain": simulate(signals["onchain"], prices, end, POLICY, migrations=migrations),
        "control": simulate(signals["control"], prices, end, POLICY, migrations=migrations),
        "onchain_dynamic_v2": simulate(
            signals["onchain"], prices, end, POLICY_V2, migrations=migrations
        ),
        "selective_v2": simulate(
            signals["selective_v2"], prices, end, POLICY_V2, migrations=migrations
        ),
    }
    for stats in arms.values():
        pnl = [tr["net_pnl_sol"] for tr in stats["trades"] if tr["status"] == "closed"]
        stats["wins"] = sum(p > 0 for p in pnl)
        stats["net_ex_best_lower_bound_sol"] = stats["pnl_lower_bound_sol"] - max([0, *pnl])
    return {
        "start": start,
        "end": end,
        "hours": (end - start) // HOUR,
        "valid_hours": len(valid),
        "original_entries": dict(original),
        "excluded": dict(exclusions),
        "control_rate": CONTROL_RATE,
        "policy": asdict(POLICY),
        "policy_v2": asdict(POLICY_V2),
        "arms": arms,
        "onchain_audit": audit,
        "version": "paper-onchain-v2",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("start", type=epoch)
    p.add_argument("end", type=epoch)
    p.add_argument("output", type=Path)
    p.add_argument("--ignore-hourly-reports", action="store_true")
    args = p.parse_args()
    result = replay(
        Path.cwd(), args.start, args.end, ignore_hourly_reports=args.ignore_hourly_reports
    )
    tmp = args.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2))
    tmp.replace(args.output)
    print(
        json.dumps(
            {k: {a: b for a, b in v.items() if a != "trades"} for k, v in result["arms"].items()}
        )
    )
