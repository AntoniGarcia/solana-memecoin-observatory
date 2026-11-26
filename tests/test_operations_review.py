import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from memecoin.config import AppConfig
from memecoin.news.store import NewsStore
from memecoin.operations.review import ReviewStore, cycle, evaluate, health_alerts, window_events
from memecoin.wallets.experiment import compare
from test_research_improvements import raw_events


def test_diagnostics_use_latest_decision_per_token(tmp_path):
    raw_events(tmp_path)
    path = tmp_path / "data.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(
            "\n"
            + json.dumps(
                {
                    "event_type": "token_metadata",
                    "mint": "other",
                    "t_wall_ns": 115e9,
                    "metadata_decision": "UNKNOWN",
                    "metadata_reasons": ["socials_unresolved"],
                }
            )
        )
        f.write(
            "\n"
            + json.dumps(
                {
                    "event_type": "token_metadata",
                    "mint": "other",
                    "t_wall_ns": 125e9,
                    "metadata_decision": "REJECT",
                    "metadata_reasons": ["no_telegram"],
                }
            )
        )
    result = compare(
        tmp_path,
        [],
        None,
        100,
        210,
        filters_only=True,
        news_events=[
            {"observed_at": 120, "promotion": True},
            {"observed_at": 130},
            {"observed_at": 300},
        ],
    )
    d = result["diagnostics"]
    assert d["metadata"]["decisions"] == {"PASS": 1, "REJECT": 1}
    assert d["metadata"]["reasons"] == {"no_telegram": 1}
    assert d["news"] == {"observed": 2, "promotion": 1, "no_explicit_contract": 1}


def test_hourly_cursor_waits_for_buffer_and_survives_restart(tmp_path):
    path = tmp_path / "review.db"
    store = ReviewStore(path)
    assert store.next_window(3700) is None
    assert store.next_window(7319) is None
    assert store.next_window(7320) == (3600, 7200)
    store.save_report({"start": 3600, "end": 7200}, tmp_path)
    assert ReviewStore(path).next_window(11000) == (7200, 10800)
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM reports").fetchone()[0] == 1


def test_failed_report_write_does_not_advance_cursor(tmp_path, monkeypatch):
    store = ReviewStore(tmp_path / "review.db")
    store.next_window(3700)

    def fail(*args):
        raise OSError("disk failure")

    monkeypatch.setattr("memecoin.operations.review.atomic_json", fail)
    with pytest.raises(OSError):
        store.save_report({"start": 3600, "end": 7200}, tmp_path)
    assert store.next_window(8000) == (3600, 7200)


def test_alert_changes_are_durable_and_do_not_spam(tmp_path):
    store = ReviewStore(tmp_path / "review.db")
    assert store.alerts({"offline": "No connection"}, 100)[0]["since"] == 100
    store = ReviewStore(tmp_path / "review.db")
    store.alerts({"offline": "No connection"}, 200)
    store.alerts({"offline": "New detail"}, 300)
    assert store.alerts({}, 400) == []
    with closing(store.connect()) as db:
        assert list(db.execute("SELECT action FROM alert_history ORDER BY at")) == [
            ("opened",),
            ("updated",),
            ("resolved",),
        ]


def test_health_detects_stale_parent_and_source_despite_live_children():
    state = {
        "status": "running",
        "at": 100,
        "components": {
            name: {"pid": 123, "last_progress": 1000} for name in ("listener", "wallets", "news")
        },
    }
    alerts = health_alerts(state, [{"name": "rss", "status": "ok", "last_attempt": 1}], 1500)
    assert set(alerts) == {"supervisor_unavailable", "news_rss"}


def test_window_reader_counts_corruption_and_excludes_future(tmp_path):
    (tmp_path / "1970-01-01.jsonl").write_bytes(
        b'{"t_wall_ns":100000000000,"event_type":"loop_lag"}\n'
        b"\x00\x00\nnull\n"
        b'{"t_wall_ns":9999000000000,"event_type":"loop_lag"}\n'
    )
    quality = {"files": [], "invalid_lines_in_selected_files": 0}
    assert len(list(window_events(tmp_path, 100, 200, quality))) == 1
    assert quality["invalid_lines_in_selected_files"] == 2


def config(tmp_path):
    cfg = AppConfig()
    return replace(
        cfg,
        storage=replace(cfg.storage, raw_dir=str(tmp_path)),
        news=replace(cfg.news, state_path=str(tmp_path / "news.db")),
    )


def test_empty_capture_excluded_not_reported_as_zero_return_success(tmp_path):
    cfg = config(tmp_path)
    NewsStore(cfg.news.state_path)
    report = evaluate(cfg, 3600, 7200)
    assert report["automatic_review"]["status"] == "excluded_coverage"
    assert "no_captured_events" in report["automatic_review"]["coverage_issues"]
    assert report["arms"]["filters"]["status"] == "insufficient_data"


def test_repeated_launches_excluded_even_without_a_restart_in_window(tmp_path):
    cfg = config(tmp_path)
    NewsStore(cfg.news.state_path)
    events = [
        {"event_type": "token_launch", "mint": "same", "t_wall_ns": stamp * 10**9}
        for stamp in (100, 101)
    ]
    (tmp_path / "1970-01-01.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events), encoding="utf-8"
    )
    report = evaluate(cfg, 90, 110)
    assert report["diagnostics"]["launched_tokens"] == 1
    assert report["diagnostics"]["repeated_launch_observations"] == 1
    assert report["automatic_review"]["coverage_issues"] == [
        "repeated_launches_possible_duplicate_collectors"
    ]


def test_missing_news_database_retries_instead_of_saving_false_empty_report(tmp_path):
    cfg = config(tmp_path)
    store = ReviewStore(tmp_path / "review.db")
    store.next_window(3700)
    result = cycle(cfg, store, tmp_path, 8000)
    codes = {a["code"] for a in result["active_alerts"]}
    assert {"news_database", "evaluation_failed"} <= codes
    assert result["report_written"] is None
    assert store.next_window(8000) == (3600, 7200)
    assert not (tmp_path / "news.db").exists()


def test_cycle_writes_a_report_only_once(tmp_path):
    cfg = config(tmp_path)
    NewsStore(cfg.news.state_path)
    store = ReviewStore(tmp_path / "review.db")
    store.next_window(3700)
    assert cycle(cfg, store, tmp_path, 8000)["report_written"]
    assert cycle(cfg, store, tmp_path, 8010)["report_written"] is None
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("SELECT count(*) FROM reports").fetchone()[0] == 1
