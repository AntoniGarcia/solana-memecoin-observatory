"""Comparaciones horarias, avisos locales y envío opcional a Telegram."""

import argparse
import asyncio
import json
import math
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from ..config import load_config, load_env_file
from ..wallets.experiment import compare
from ..wallets.lock import collector_lock
from ..wallets.ranking import rank_wallets
from ..wallets.store import ResearchStore
from .control import atomic_json, read_state, sleep_or_stop, stopping
from .telegram import Outbox, reload_settings

DIRECTORY = Path("data/operations")
HOUR = 3600
INTERVAL = 60
FLUSH_GRACE = 120


def read_news(path, start, end):
    # Missing data is an error, not an empty successful collection.
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        events = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT payload FROM observations WHERE observed_at>=? AND observed_at<=? "
                "ORDER BY observed_at,id",
                (start, end),
            )
        ]
        db.row_factory = sqlite3.Row
        sources = [dict(r) for r in db.execute("SELECT * FROM sources")]
    return events, sources


def window_events(raw_dir, start, end, quality):
    """Daily UTC files, including one prior day for known launches; bounded memory."""
    first = datetime.fromtimestamp(start, UTC).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end, UTC).date()
    for day in range((last - first).days + 1):
        path = Path(raw_dir) / f"{first + timedelta(days=day)}.jsonl"
        if not path.exists():
            continue
        quality["files"].append(path.name)
        with path.open("rb") as handle:
            # Fix the snapshot extent: do not chase the live writer indefinitely.
            remaining = path.stat().st_size
            while remaining:
                line = handle.readline(remaining)
                remaining -= len(line)
                if not line:
                    break
                try:
                    event = json.loads(line)
                    stamp = event["t_wall_ns"] / 1e9
                    if not math.isfinite(stamp) or not isinstance(event.get("event_type"), str):
                        raise ValueError("invalid event")
                except (ValueError, UnicodeError, TypeError, KeyError):
                    quality["invalid_lines_in_selected_files"] += 1
                    continue
                if stamp <= end:
                    yield event


def evaluate(cfg, start, end):
    if end <= start or end > time.time():
        raise ValueError("periodo inválido o futuro")
    quality = {"files": [], "invalid_lines_in_selected_files": 0}
    events, _ = read_news(cfg.news.state_path, start, end)
    report = compare(
        cfg.storage.raw_dir,
        [],
        None,
        start,
        end,
        filters_only=True,
        news_events=events,
        event_source=window_events(cfg.storage.raw_dir, start, end, quality),
    )
    issues = []
    if quality["invalid_lines_in_selected_files"]:
        issues.append("invalid_raw_lines")
    if report["diagnostics"]["largest_event_silence_s"] > 600:
        issues.append("event_silence_over_10_minutes")
    if any(
        e["type"] in {"run_start", "queue_drop"} or (e.get("gap_ms") or 0) > 600_000
        for e in report["coverage_events"]
    ):
        issues.append("capture_restart_drop_or_long_disconnect")
    if not report["diagnostics"]["event_counts"]:
        issues.append("no_captured_events")
    if report["diagnostics"]["repeated_launches_across_runs_or_unknown"]:
        issues.append("repeated_launches_possible_duplicate_collectors")
    report["automatic_review"] = {
        "version": 2,
        "excluded_ambiguous_tokens": report["diagnostics"]["ambiguous_repeated_mints"],
        "quality": quality,
        "coverage_issues": issues,
        "status": "excluded_coverage" if issues else "exploratory_only",
        "input_scope": "UTC daily raw files covering window and previous day",
        "limitations": [
            "no detected gap does not prove complete capture",
            "signals near window end may lack an exit; keep unobservable cost bound",
            "hourly capital resets; do not sum hourly PnL as a continuous portfolio",
            "no historical metadata state carried into window",
        ],
    }
    return report


def recheck(cfg, directory):
    results = []
    for path in sorted((directory / "reports").glob("filters-news-*.json")):
        old = json.loads(path.read_text(encoding="utf-8"))
        if old.get("automatic_review", {}).get("version", 1) >= 2:
            continue
        destination = directory / "reports/review-v2" / path.name
        if destination.exists():
            report = json.loads(destination.read_text(encoding="utf-8"))
        else:
            report = evaluate(cfg, old["start"], old["end"])
            report["reanalysis_of"] = str(path)
            atomic_json(destination, report)
        results.append({"path": str(destination), "status": report["automatic_review"]["status"]})
    return results


class ReviewStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY, start REAL);
                CREATE TABLE IF NOT EXISTS reports (start REAL PRIMARY KEY, end REAL, path TEXT);
                CREATE TABLE IF NOT EXISTS alerts (code TEXT PRIMARY KEY, since REAL, detail TEXT);
                CREATE TABLE IF NOT EXISTS alert_history (
                    at REAL, code TEXT, action TEXT, detail TEXT);
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def next_window(self, now):
        with closing(self.connect()) as db, db:
            # Begin at the current UTC hour. Its initial partial coverage remains visible.
            db.execute("INSERT OR IGNORE INTO cursor VALUES (1,?)", (now // HOUR * HOUR,))
            start = db.execute("SELECT start FROM cursor WHERE id=1").fetchone()[0]
        return (start, start + HOUR) if start + HOUR + FLUSH_GRACE <= now else None

    def save_report(self, report, directory):
        start, end = report["start"], report["end"]
        path = Path(directory) / f"filters-news-{int(start)}-{int(end)}.json"
        atomic_json(path, report)
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?)", (start, end, str(path)))
            db.execute("UPDATE cursor SET start=? WHERE id=1", (end,))
        return path

    def alerts(self, current, now):
        with closing(self.connect()) as db, db:
            previous = dict(db.execute("SELECT code,detail FROM alerts"))
            for code in sorted(previous.keys() | current.keys()):
                if code not in current:
                    action, detail = "resolved", previous[code]
                    db.execute("DELETE FROM alerts WHERE code=?", (code,))
                elif code not in previous or previous[code] != current[code]:
                    action, detail = "opened" if code not in previous else "updated", current[code]
                    db.execute(
                        "INSERT INTO alerts VALUES (?,?,?) ON CONFLICT(code) DO UPDATE "
                        "SET detail=excluded.detail",
                        (code, now, detail),
                    )
                else:
                    continue
                db.execute(
                    "INSERT INTO alert_history VALUES (?,?,?,?)", (now, code, action, detail)
                )
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM alerts ORDER BY code")]

    def latest_report(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT path FROM reports ORDER BY start DESC LIMIT 1").fetchone()
        return row[0] if row else None


def health_alerts(state, sources, now):
    alerts = {}
    if state.get("status") != "running" or now - (state.get("at") or 0) > 60:
        alerts["supervisor_unavailable"] = "El supervisor no tiene un estado reciente en ejecución."
    components = state.get("components", {})
    for name, limit in (("listener", 900), ("wallets", 2400), ("news", 1200)):
        component = components.get(name, {})
        if (
            not component.get("pid")
            or component.get("stop_reason")
            or now - (component.get("last_progress") or 0) > limit
        ):
            alerts[f"component_{name}"] = (
                f"{name}: sin proceso o progreso reciente; revisar registro."
            )
    if not sources:
        alerts["news_sources_missing"] = "Aún no hay estado de las fuentes de noticias."
    for source in sources:
        if (
            source["status"] not in {"ok", "not_modified"}
            or now - (source["last_attempt"] or 0) > 1200
        ):
            alerts[f"news_{source['name']}"] = "Fuente de noticias con error o consulta atrasada."
    return alerts


def metadata_alerts(state, now):
    if not state or state.get("status") == "missing":
        return {}
    if now - state.get("at", 0) > 900:
        return {"metadata_monitor_stale": "El diagnóstico de metadatos no se actualiza."}
    queued = state.get("metadata_fetch_queue", 0)
    limit = state.get("metadata_fetch_queue_limit", 64)
    if queued >= max(1, limit * 0.8):
        return {"metadata_saturated": "La cola de metadatos está cerca de su límite."}
    submitted = state.get("metadata_fetch_submitted", 0)
    if (
        submitted >= 10
        and state.get("metadata_fetch_success_age_s", 0) > 1800
        and state.get("metadata_fetch_ok", 0) < submitted / 2
    ):
        return {"metadata_low_coverage": "La muestra no está resolviendo suficientes metadatos."}
    return {}


def cycle(cfg, store, directory, now):
    alerts, report_path = {}, None
    try:
        _, sources = read_news(cfg.news.state_path, now, now)
        if cfg.news.enabled_sources and sources:
            allowed = set(cfg.news.enabled_sources) | {"dex_market"}
            filtered = [s for s in sources if s["name"] in allowed]
            if filtered:
                sources = filtered
    except (sqlite3.Error, ValueError, OSError):
        sources = []
        alerts["news_database"] = "No se pudo leer la base de noticias."
    alerts.update(health_alerts(read_state(directory / "status.json"), sources, now))
    alerts.update(metadata_alerts(read_state(directory / "listener-status.json"), now))
    last_write = max(
        (p.stat().st_mtime for p in Path(cfg.storage.raw_dir).glob("*.jsonl")), default=0
    )
    if now - last_write > 900:
        alerts["capture_not_writing"] = "No se han escrito datos crudos en los últimos 15 minutos."
    if shutil.disk_usage(directory).free < 1024**3:
        alerts["disk_space"] = "Queda menos de 1 GiB libre en el disco de datos."
    window = store.next_window(now)
    if window:
        try:
            report = evaluate(cfg, *window)
            report_path = str(store.save_report(report, directory / "reports"))
        except Exception as exc:
            # Do not emit request URLs, credentials or untrusted error text.
            alerts["evaluation_failed"] = f"La evaluación se reintentará: {type(exc).__name__}."
    research_path = directory / "research-status.json"
    if Path(cfg.wallets.state_path).exists() and (
        not research_path.exists() or now - research_path.stat().st_mtime >= 3600
    ):
        try:
            research = ResearchStore(cfg.wallets.state_path)
            completed = [w["state"].get("last_scan_completed_at", 0) for w in research.wallets()]
            cutoff = min(completed) if completed and min(completed) else now
            ranking = rank_wallets(research, cutoff)
            atomic_json(
                research_path,
                {
                    "at": now,
                    "status": "observation_only",
                    "train_until": cutoff,
                    "eligible_wallets": sum(row["eligible"] for row in ranking),
                    "ranking": ranking,
                    "capture": research.status(),
                },
            )
        except Exception as exc:
            alerts["wallet_evaluation_failed"] = (
                f"No se actualizó el ranking: {type(exc).__name__}."
            )
    active = store.alerts(alerts, now)
    status = {
        "at": now,
        "status": "running",
        "active_alerts": active,
        "report_written": report_path,
        "latest_report": store.latest_report(),
        "due_window": window,
    }
    atomic_json(directory / "review-status.json", status)
    return status


async def watch(cfg, store, directory, stop_file, env_file=None):
    outbox = Outbox(directory / "telegram.sqlite3")
    async with httpx.AsyncClient(
        timeout=cfg.health.request_timeout_s, follow_redirects=False
    ) as client:
        while not stopping(stop_file):
            status = await asyncio.to_thread(cycle, cfg, store, directory, time.time())
            health = await asyncio.to_thread(reload_settings, cfg.health, env_file)
            await asyncio.to_thread(outbox.sync, health, status["active_alerts"], time.time())
            status["telegram"] = await outbox.deliver(client, health, time.time())
            await asyncio.to_thread(atomic_json, directory / "review-status.json", status)
            print(json.dumps(status), flush=True)
            if await sleep_or_stop(INTERVAL, stop_file):
                break


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="config/default.toml")
    ap.add_argument("--env-file")
    ap.add_argument("--stop-file")
    ap.add_argument("command", choices=("watch", "status", "evaluate", "recheck"))
    ap.add_argument("--start", type=float, help="Unix seconds for manual evaluation")
    ap.add_argument("--end", type=float)
    args = ap.parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file)
    cfg = load_config(args.config)
    if args.command == "status":
        state = read_state(DIRECTORY / "review-status.json")
        state["stale"] = time.time() - (state.get("at") or 0) > 180
        print(json.dumps(state, indent=2))
    elif args.command == "recheck":
        print(json.dumps(recheck(cfg, DIRECTORY), indent=2))
    elif args.command == "evaluate":
        if args.start is None or args.end is None:
            ap.error("evaluate requiere --start y --end")
        report = evaluate(cfg, args.start, args.end)
        path = DIRECTORY / "reports" / f"manual-{int(args.start)}-{int(args.end)}.json"
        atomic_json(path, report)
        print(
            json.dumps(
                {
                    "report": str(path),
                    "diagnostics": report["diagnostics"],
                    "review": report["automatic_review"],
                },
                indent=2,
            )
        )
    else:
        with collector_lock(DIRECTORY / "review"):
            store = ReviewStore(DIRECTORY / "review.sqlite3")
            asyncio.run(watch(cfg, store, DIRECTORY, args.stop_file, args.env_file))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
