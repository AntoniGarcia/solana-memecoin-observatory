import json
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from memecoin.config import HealthConfig, MetadataFetchConfig
from memecoin.ingest.metadata_fetcher import MetadataFetcher
from memecoin.news.store import NewsStore
from memecoin.operations.review import evaluate
from memecoin.operations.telegram import Outbox, reload_settings, send
from memecoin.operations.telegram_setup import save_settings
from test_operations_review import config
from test_tracker import FakeRpc, _FakeClock, _tracker


def telegram_cfg():
    return replace(
        HealthConfig(),
        telegram_enabled=True,
        telegram_bot_token="123:TEST",
        telegram_chat_id="1234",
    )


async def test_disabled_telegram_never_makes_a_request():
    client = SimpleNamespace(post=AsyncMock())
    assert (await send(client, HealthConfig(), "test")).status == "disabled"
    client.post.assert_not_called()


@pytest.mark.parametrize(
    "code,body,status,delay",
    [
        (200, {"ok": True}, "sent", 60),
        (200, {"ok": False, "error_code": 403}, "blocked", 60),
        (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 500}}, "retry", 500),
        (503, {"ok": False}, "retry", 60),
    ],
)
async def test_delivery_checks_telegram_response(code, body, status, delay):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(code, json=body))
    ) as client:
        result = await send(client, telegram_cfg(), "hello")
    assert (result.status, result.retry_after) == (status, delay)


async def test_timeout_never_exposes_token(caplog):
    client = SimpleNamespace(post=AsyncMock(side_effect=httpx.ConnectError("123:TEST in URL")))
    assert (await send(client, telegram_cfg(), "hello")).status == "retry"
    assert "123:TEST" not in caplog.text


async def test_outbox_restarts_without_spam_and_honors_rate_limit_for_all_messages(tmp_path):
    path = tmp_path / "outbox.db"
    cfg = telegram_cfg()
    alerts = [{"code": "a", "detail": "first"}, {"code": "b", "detail": "second"}]
    box = Outbox(path)
    box.sync(cfg, alerts, 100)
    box = Outbox(path)
    box.sync(cfg, alerts, 101)
    calls = []

    def limited(r):
        calls.append(r)
        return httpx.Response(
            429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 500}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(limited)) as client:
        await box.deliver(client, cfg, 101)
        await box.deliver(client, cfg, 200)
    assert len(calls) == 1
    with closing(box.connect()) as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
        assert db.execute("SELECT min(next_attempt) FROM messages").fetchone()[0] == 601
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True}))
    ) as client:
        result = await box.deliver(client, cfg, 601)
        assert result["messages"] == {"sent": 2}
    box.sync(cfg, [], 602)
    with closing(box.connect()) as db:
        assert db.execute("SELECT count(*) FROM messages WHERE status='pending'").fetchone()[0] == 2


def test_changed_destination_does_not_receive_old_messages(tmp_path):
    box = Outbox(tmp_path / "outbox.db")
    box.sync(telegram_cfg(), [{"code": "a", "detail": "old"}], 100)
    box.sync(replace(telegram_cfg(), telegram_chat_id="999"), [], 101)
    with closing(box.connect()) as db:
        assert db.execute("SELECT status FROM messages").fetchone() == ("expired",)


def test_setup_preserves_other_env_settings_and_reloads_without_exposing_values(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# settings\nMEMECOIN__RPC__URL=private\n")
    save_settings(path, "123:TEST", "1234")
    save_settings(path, "123:NEW", "5678")
    assert path.read_text().count("TELEGRAM_BOT_TOKEN=") == 1
    assert "MEMECOIN__RPC__URL=private" in path.read_text()
    cfg = reload_settings(HealthConfig(), path)
    assert cfg.telegram_enabled and cfg.telegram_bot_token == "123:NEW"
    with pytest.raises(ValueError):
        save_settings(path, "123:T\nINJECTION=yes", "1234")


async def test_checkpoints_resume_with_original_age_and_expire_old_slots(tmp_path, monkeypatch):
    clock = SimpleNamespace(time=lambda: 1000.0, monotonic=lambda: 100.0)
    monkeypatch.setattr("memecoin.tracking.tracker.time", clock)
    path = str(tmp_path / "pending.json")
    first, _ = _tracker(FakeRpc(), checkpoints_min=(1, 15), pending_state_path=path)
    first.track("mint", "curve")
    await first._save()
    clock.time = lambda: 1300.0
    clock.monotonic = lambda: 10.0
    second, _ = _tracker(FakeRpc(), checkpoints_min=(1, 15), pending_state_path=path)
    second._restore()
    assert second.stats()["tracking_restored"] == 1
    assert second.stats()["tracking_expired_on_resume"] == 1
    due, _, _, _, launched = second._heap[0]
    assert due == 610 and 10 - launched == 300


def test_corrupt_checkpoint_state_does_not_prevent_new_capture(tmp_path):
    path = tmp_path / "pending.json"
    path.write_bytes(b"\0" * 20)
    tracker, _ = _tracker(FakeRpc(), pending_state_path=str(path))
    tracker._restore()
    assert tracker.stats()["tracking_restore_errors"] == 1
    assert tracker.track("mint", "curve")
    assert len(list(tmp_path.glob("pending-corrupt-*.json"))) == 1


async def test_metadata_rate_limit_pauses_other_workers_and_limits_body(monkeypatch):
    fetcher = MetadataFetcher(
        replace(MetadataFetchConfig(), max_bytes=20), _FakeClock(), "run", lambda e: None, lambda: 1
    )
    fetcher._bucket.acquire = AsyncMock()
    waits = []

    async def sleep(delay):
        waits.append(delay)

    monkeypatch.setattr("memecoin.ingest.metadata_fetcher.asyncio.sleep", sleep)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "120"}),
            httpx.Response(200, content=b"x" * 21),
        ]
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: next(responses))
    ) as client:
        fetcher._client = client
        assert (await fetcher._download("https://example.com/a"))[0] == 429
        with pytest.raises(ValueError):
            await fetcher._download("https://example.com/b")
    assert len(waits) == 1 and waits[0] > 119


def test_same_run_repeated_token_is_excluded_without_discarding_entire_hour(tmp_path):
    cfg = config(tmp_path)
    NewsStore(cfg.news.state_path)
    events = [
        {
            "event_type": "token_launch",
            "mint": "same",
            "run_id": "one",
            "t_wall_ns": t * 10**9,
            "metadata_decision": "PASS",
            "rules_decision": "PASS",
        }
        for t in (100, 101)
    ]
    events.append(
        {
            "event_type": "token_launch",
            "mint": "clean",
            "run_id": "one",
            "t_wall_ns": 102e9,
            "metadata_decision": "PASS",
            "rules_decision": "PASS",
        }
    )
    (tmp_path / "1970-01-01.jsonl").write_text("\n".join(json.dumps(e) for e in events))
    report = evaluate(cfg, 90, 120)
    assert report["automatic_review"]["status"] == "exploratory_only"
    assert report["automatic_review"]["excluded_ambiguous_tokens"] == 1
    assert report["arms"]["filters"]["signals"] == 1
