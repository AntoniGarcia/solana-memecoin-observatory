import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from memecoin.config import AppConfig, MetadataFetchConfig, NewsConfig
from memecoin.ingest.metadata_fetcher import FetchRequest, MetadataFetcher, normalize_uri
from memecoin.news.runner import collect, retry_delay
from memecoin.news.store import NewsStore
from memecoin.operations.control import read_state
from memecoin.operations.review import metadata_alerts
from memecoin.rpc.persistent import PersistentCreditAccountant
from memecoin.runner_live import LiveRunner
from memecoin.screening.worker import inclusion_probability
from test_tracker import _FakeClock


def fetcher(**kwargs):
    events = []
    instance = MetadataFetcher(
        replace(MetadataFetchConfig(), **kwargs), _FakeClock(), "r", events.append, lambda: 1
    )
    return instance, events


def test_metadata_sample_is_reproducible_subset_of_screening():
    instance, _ = fetcher(sample_rate=0.005, sample_seed="sprint2", queue_maxsize=10000)
    selected = set()
    for i in range(10000):
        mint = str(i)
        if instance.submit(mint, "https://example.com/meta"):
            selected.add(mint)
            assert inclusion_probability(mint, 0.05, "sprint2")[0]
    again, _ = fetcher(sample_rate=0.005, sample_seed="sprint2", queue_maxsize=10000)
    assert selected == {str(i) for i in range(10000) if again.selection(str(i))[0]}
    assert 0 < len(selected) < 100
    assert instance.stats()["metadata_fetch_skipped_sampling"] == 10000 - len(selected)


def test_recent_pass_outside_sample_gets_one_metadata_request(monkeypatch):
    instance, _ = fetcher(sample_rate=0)
    now = [10]
    monkeypatch.setattr("memecoin.ingest.metadata_fetcher.time.monotonic", lambda: now[0])
    for mint in ("pass", "reject", "old"):
        assert not instance.submit(mint, "ipfs://example")
    assert not instance.screen_result("reject", False)
    now[0] += 30
    assert instance.screen_result("pass", True)
    queued, request = instance._queue.get_nowait()
    assert queued == 10 and request.selection == "screen_pass"
    assert not instance.screen_result("pass", True)
    now[0] += 200
    assert not instance.screen_result("old", True)
    assert instance.stats()["metadata_fetch_screen_pass_submitted"] == 1


async def test_expired_metadata_never_requests_or_claims_resolution():
    instance, events = fetcher(max_age_s=1)
    instance._fetch_one = AsyncMock()
    instance._queue.put((time.monotonic() - 2, FetchRequest("mint", "https://example.com/a")))
    instance._queue.close()
    await instance._worker(0)
    instance._fetch_one.assert_not_called()
    assert events[0]["error"] == "metadata_deadline_exceeded"
    assert events[0]["socials_resolved"] is False


async def test_metadata_deadline_bounds_slow_request():
    instance, events = fetcher(max_age_s=1)

    async def blocked(req):
        await asyncio.sleep(30)

    instance._fetch_one = blocked
    instance._queue.put((time.monotonic() - 0.98, FetchRequest("mint", "https://example.com/a")))
    instance._queue.close()
    await asyncio.wait_for(instance._worker(0), timeout=1)
    assert events[0]["error"] == "metadata_deadline_exceeded"


async def test_metadata_429_does_not_pause_other_origin(monkeypatch):
    instance, _ = fetcher()
    instance._bucket.acquire = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr("memecoin.ingest.metadata_fetcher.asyncio.sleep", sleep)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(429, headers={"Retry-After": "600"})
            if r.url.host == "limited.test"
            else httpx.Response(200, json={})
        )
    ) as client:
        instance._client = client
        assert (await instance._download("https://limited.test/a"))[0] == 429
        assert (await instance._download("https://healthy.test/b"))[0] == 200
    sleep.assert_not_called()


def test_wallet_budget_is_paced_and_survives_restart(tmp_path):
    path = tmp_path / "credits.db"
    account = PersistentCreditAccountant(path)
    now = datetime(2026, 11, 2, tzinfo=UTC).timestamp()
    assert account.wallet_cycle_budget(900, 150, now)["cycle_credit_limit"] == 31
    with account._connect() as db:
        db.execute("INSERT INTO rpc_credits VALUES ('2026-11-02','wallets','getTransaction',3000)")
    restarted = PersistentCreditAccountant(path)
    assert restarted.wallet_cycle_budget(900, 150, now)["cycle_credit_limit"] == 0
    assert restarted.wallet_cycle_budget(900, 150, now + 86400)["cycle_credit_limit"] == 31
    assert restarted.wallet_cycle_budget(900, 10, now + 86400)["cycle_credit_limit"] == 10


async def test_news_429_wait_persists_and_does_not_spend_again(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "memecoin.news.runner.SOURCES", {"solana_official": "https://solana.com/news"}
    )
    monkeypatch.setattr("memecoin.news.runner.asyncio.sleep", AsyncMock())
    path = tmp_path / "news.db"
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "7200"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        store = NewsStore(path)
        await collect(client, store, NewsConfig())
        before = store.status()["requests"]
        await collect(client, NewsStore(path), NewsConfig())
    assert len(calls) == 1
    assert NewsStore(path).status()["requests"] == before
    with store.connect() as db:
        retry = db.execute("SELECT retry_at FROM retry_schedule").fetchone()[0]
    assert retry > time.time() + 7100
    assert not store.ready("https://solana.com/news", retry - 1)
    assert store.ready("https://solana.com/news", retry)
    store.clear_retry("https://solana.com/news")
    assert store.ready("https://solana.com/news")


@pytest.mark.parametrize("value", ["bad", "NaN", "-10"])
def test_news_bad_retry_after_has_safe_delay(value):
    response = httpx.Response(
        429, headers={"Retry-After": value}, request=httpx.Request("GET", "https://solana.com/news")
    )
    assert (
        retry_delay(httpx.HTTPStatusError("limited", request=response.request, response=response))
        == 1800
    )


def test_metadata_quality_alerts_can_recover():
    state = {"at": 100, "metadata_fetch_queue": 60, "metadata_fetch_queue_limit": 64}
    assert "metadata_saturated" in metadata_alerts(state, 100)
    state.update(
        metadata_fetch_queue=0,
        metadata_fetch_submitted=20,
        metadata_fetch_ok=2,
        metadata_fetch_success_age_s=2000,
    )
    assert "metadata_low_coverage" in metadata_alerts(state, 100)
    state.update(metadata_fetch_ok=18, metadata_fetch_success_age_s=10)
    assert metadata_alerts(state, 100) == {}


async def test_listener_report_is_readable_by_operational_monitor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = AppConfig()
    cfg = replace(cfg, watchdog=replace(cfg.watchdog, report_interval_s=0.01))
    runner = LiveRunner(cfg)
    task = asyncio.create_task(runner._report_task())
    path = tmp_path / "data/operations/listener-status.json"
    try:
        async with asyncio.timeout(3):
            while not path.exists():
                await asyncio.sleep(0.01)
        state = read_state(path)
        assert state["status"] == "running"
        assert state["metadata_fetch_sample_rate"] == 1.0
        assert metadata_alerts(state, time.time()) == {}
        assert metadata_alerts(read_state(tmp_path / "missing.json"), time.time()) == {}
    finally:
        runner._stop.set()
        await task


def test_portable_ipfs_paths_keep_content_and_do_not_forward_credentials():
    gateways = ("https://ipfs.filebase.io/ipfs/",)
    assert normalize_uri("https://ipfs.io/ipfs/QmABC/meta.json", gateways) == [
        "https://ipfs.filebase.io/ipfs/QmABC/meta.json"
    ]
    for uri in (
        "https://ipfs.io/ipfs/QmABC?token=secret",
        "https://user:secret@ipfs.io/ipfs/QmABC",
        "https://example.com/ipfs/QmABC",
        "https://ipfs.io/ipns/site",
    ):
        assert normalize_uri(uri, gateways) == [uri]


async def test_canonical_ipfs_fetch_records_gateway_without_rewriting_original_uri():
    instance, events = fetcher(gateways=("https://ipfs.filebase.io/ipfs/",))
    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(200, json={"name": "Test", "telegram": "https://t.me/test"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        instance._client = client
        await instance._fetch_one(FetchRequest("mint", "https://ipfs.io/ipfs/QmABC", "Test", "T"))
    assert requested == ["https://ipfs.filebase.io/ipfs/QmABC"]
    assert events[0]["uri"] == "https://ipfs.io/ipfs/QmABC"
    assert events[0]["metadata_gateway"] == "ipfs.filebase.io"
    assert events[0]["socials_resolved"] is True
