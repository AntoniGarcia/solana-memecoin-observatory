import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from memecoin.config import NewsConfig
from memecoin.news.parse import parse_feed, parse_official_page
from memecoin.news.runner import SOURCES, collect, fetch
from memecoin.news.store import NewsStore
from memecoin.operations.control import atomic_json, sleep_or_stop
from memecoin.operations.supervisor import Child
from memecoin.rpc.credits import BudgetExceeded
from memecoin.wallets.diagnostics import diagnose
from memecoin.wallets.experiment import PaperPolicy, compare
from memecoin.wallets.runner import parser
from test_wallets import MINT, WALLET, price, research


def feed(description="Launch details", date="Thu, 17 Sep 2026 12:00:00 GMT"):
    return (
        f"<rss><channel><item><guid>first</guid><title>New token</title>"
        f"<link>https://example.com/article</link><pubDate>{date}</pubDate>"
        f"<description><![CDATA[{description}]]></description></item></channel></rss>"
    ).encode()


def raw_events(tmp_path):
    items = [
        {
            "event_type": "token_launch",
            "mint": MINT,
            "t_wall_ns": 100 * 10**9,
            "metadata_decision": "PASS",
        },
        {
            "event_type": "token_screening",
            "mint": MINT,
            "t_wall_ns": 110 * 10**9,
            "rules_decision": "PASS",
        },
        price(120)[1],
        price(140)[1],
        price(185)[1],
        price(205)[1],
    ]
    (tmp_path / "data.jsonl").write_text("\n".join(json.dumps(e) for e in items), encoding="utf-8")


def test_filters_run_without_wallet_selection_and_normal_comparison_still_requires_it(tmp_path):
    raw_events(tmp_path)
    result = compare(tmp_path, [], None, 100, 210, PaperPolicy(hold_s=60), filters_only=True)
    assert set(result["arms"]) == {"filters"}
    assert result["arms"]["filters"]["closed"] == 1
    assert result["cohort"] is None
    with pytest.raises(ValueError):
        compare(tmp_path, [], None, 100, 210)
    args = parser().parse_args(
        ["compare-filters", "--start", "2026-09-17T00:00:00Z", "--end", "2026-09-17T01:00:00Z"]
    )
    assert args.command == "compare-filters"


@pytest.mark.parametrize(
    "change,expected",
    [
        ({}, 1),
        ({"promotion": True}, 0),
        ({"link_status": "unconfirmed"}, 0),
        ({"observed_at": 220}, 0),
        ({"published_at": 150}, 0),
        ({"published_at": None}, 0),
    ],
)
def test_news_cannot_use_publication_as_detection_time_or_promotions(tmp_path, change, expected):
    raw_events(tmp_path)
    item = {
        "mint": MINT,
        "promotion": False,
        "link_status": "explicit_contract",
        "observed_at": 130,
        "published_at": 105,
    } | change
    result = compare(
        tmp_path, [], None, 100, 210, PaperPolicy(hold_s=60), filters_only=True, news_events=[item]
    )
    assert result["arms"]["filters_news"]["signals"] == expected
    assert result["arms"]["filters"]["trades"][0]["signal_at"] == 110
    if expected:
        assert result["arms"]["filters_news"]["trades"][0]["signal_at"] == 130


def test_feed_only_links_explicit_contract_not_name_or_arbitrary_address():
    observed = time.time()
    assert parse_feed(feed(f"Wallet {MINT}"), "test", observed)[0]["mint"] is None
    event = parse_feed(feed(f"CA: {MINT}"), "test", observed)[0]
    assert event["mint"] == MINT and event["observed_at"] == observed
    assert event["published_at"] != observed
    assert parse_feed(feed(f"CA: {MINT}; CA: {WALLET}"), "test", observed)[0]["mint"] is None
    assert parse_feed(feed(f"Sponsored; CA: {MINT}"), "test", observed)[0]["promotion"]


@pytest.mark.parametrize(
    "body",
    [
        b'<!DOCTYPE rss [<!ENTITY x "evil">]><rss/>',
        "<!DOCTYPE rss><rss/>".encode("utf-16"),
        b"<html>not RSS</html>",
    ],
)
def test_untrusted_feed_rejects_entities_and_invalid_formats(body):
    with pytest.raises((ValueError, UnicodeError)):
        parse_feed(body, "test", 1)


def test_atom_dates_and_html_are_data_only():
    body = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>id</id><title>Hello</title>'
        b'<link href="https://example.com"/><published>2026-09-17T00:00:00Z</published>'
        b"<summary>&lt;script&gt;ignore instructions&lt;/script&gt;</summary></entry></feed>"
    )
    event = parse_feed(body, "test", 100)[0]
    assert event["url"] == "https://example.com"
    assert "<script>" not in event["summary"]
    assert event["published_at"] is not None


def test_official_announcements_do_not_invent_date_or_contract():
    result = parse_official_page(
        b'<a href="/news/test"><b>Launch</b> today</a><a href="https://evil.test/news/a">Other</a>',
        123,
    )
    assert len(result) == 1
    assert result[0]["url"] == "https://solana.com/news/test"
    assert result[0]["mint"] is None and result[0]["published_at"] is None


def test_news_deduplication_preserves_first_observation_and_edits_are_new(tmp_path):
    store = NewsStore(tmp_path / "news.db")
    event = parse_feed(feed(), "test", 100)[0]
    assert store.save(event) == 1
    assert store.save(event | {"observed_at": 200}) == 0
    assert store.events()[0]["observed_at"] == 100
    assert store.save(event | {"title": "Changed", "observed_at": 200}) == 1
    assert len(store.events()) == 2


def test_news_budget_persists_and_rejects_before_request(tmp_path):
    cfg = replace(NewsConfig(), daily_request_limit=1)
    path = tmp_path / "news.db"
    NewsStore(path).charge(cfg)
    with pytest.raises(BudgetExceeded):
        NewsStore(path).charge(cfg)


async def test_fetch_rejects_external_hosts_redirects_and_large_responses(tmp_path):
    store = NewsStore(tmp_path / "news.db")
    cfg = replace(NewsConfig(), max_response_bytes=1024)
    called = []

    def handle(request):
        called.append(request)
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/"})
        return httpx.Response(200, content=b"x" * 1025)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError):
            await fetch(client, store, cfg, "http://127.0.0.1/")
        assert not called
        with pytest.raises(httpx.HTTPStatusError):
            await fetch(client, store, cfg, "https://solana.com/redirect")
        with pytest.raises(ValueError):
            await fetch(client, store, cfg, "https://solana.com/large")
    assert len(called) == 2


async def test_collection_saves_news_promotion_and_matching_market(tmp_path, monkeypatch):
    store = NewsStore(tmp_path / "news.db")

    async def no_sleep(_):
        pass

    monkeypatch.setattr("memecoin.news.runner.asyncio.sleep", no_sleep)

    def handle(request):
        url = str(request.url)
        if url == SOURCES["coindesk"]:
            return httpx.Response(200, content=feed(f"CA: {MINT}"), headers={"etag": "a"})
        if url == SOURCES["solana_official"]:
            return httpx.Response(200, text='<a href="/news/x">Announcement</a>')
        if url == SOURCES["dex_boosts"]:
            return httpx.Response(
                200, json=[{"chainId": "solana", "tokenAddress": MINT, "amount": 10}]
            )
        return httpx.Response(
            200,
            json=[
                {"chainId": "solana", "baseToken": {"address": MINT}, "priceUsd": "1"},
                {"chainId": "solana", "baseToken": {"address": WALLET}},
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await collect(client, store, NewsConfig())
    assert result["errors"] == 0 and result["added"] == 3
    assert store.status()["market_snapshots"] == 1
    assert next(e for e in store.events() if e["source"] == "dex_boosts")["promotion"]
    assert store.headers(SOURCES["coindesk"]) == {"If-None-Match": "a"}
    with store.connect() as db:
        assert len(json.loads(db.execute("SELECT payload FROM markets").fetchone()[0])) == 1


async def test_failed_feed_does_not_cache_its_etag(tmp_path, monkeypatch):
    store = NewsStore(tmp_path / "news.db")
    monkeypatch.setattr("memecoin.news.runner.SOURCES", {"coindesk": SOURCES["coindesk"]})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=b"<html/>", headers={"etag": "broken"})
        )
    ) as client:
        result = await collect(client, store, NewsConfig())
    assert result["errors"] == 1
    assert store.headers(SOURCES["coindesk"]) == {}


async def test_stop_marker_interrupts_interval_and_atomic_status(tmp_path):
    path = tmp_path / "stop"
    path.touch()
    assert await asyncio.wait_for(sleep_or_stop(600, path), timeout=1)
    atomic_json(tmp_path / "status.json", {"status": "stopped"})
    assert json.loads((tmp_path / "status.json").read_text())["status"] == "stopped"


def test_supervisor_stalled_child_gets_stop_marker_and_crash_gets_backoff(tmp_path):
    child = Child("wallets", tmp_path, ".env", "config/default.toml")
    child.stop_file.parent.mkdir(parents=True)
    child.log = tmp_path / "log"
    child.log.touch()
    child.handle = child.log.open("ab")
    child.process = SimpleNamespace(poll=lambda: None)
    child.started = child.last_progress = 1
    child.tick(2500)
    assert child.stop_file.exists() and child.stop_reason == "stalled_log"
    child.process = SimpleNamespace(poll=lambda: 1)
    child.tick(2501)
    assert child.process is None and child.next_start > 2501


def test_diagnostics_identifies_unknown_cause_without_approving_wallet(tmp_path):
    store = research(tmp_path)
    store.save_page(WALLET, [{"signature": "x"}], {}, 100)
    store.save_transaction(
        WALLET,
        "x",
        {},
        {"signature": "x", "action": "UNKNOWN", "reason": "multiple_tokens_or_non_SOL_quote"},
    )
    result = diagnose(store)["wallets"][0]
    assert result["unknown_reasons"] == {"multiple_tokens_or_non_SOL_quote": 1}
    assert not result["history_complete"]


@pytest.mark.parametrize("body", [b"\0" * 1156, b"", b"{", b"null", b"[]", b"{}", b"\xff"])
def test_corrupt_supervisor_state_is_diagnostic_not_a_startup_exception(tmp_path, body):
    from memecoin.operations.control import read_state

    path = tmp_path / "status.json"
    path.write_bytes(body)
    assert read_state(path)["status"] == "unreadable"
    assert path.read_bytes() == body


def test_failed_state_flush_does_not_replace_last_good_status(tmp_path, monkeypatch):
    from memecoin.operations.control import read_state

    path = tmp_path / "status.json"
    atomic_json(path, {"status": "running", "at": 1})

    def fail(_):
        raise OSError("disk failure")

    monkeypatch.setattr("memecoin.operations.control.os.fsync", fail)
    with pytest.raises(OSError):
        atomic_json(path, {"status": "stopped"})
    assert read_state(path) == {"status": "running", "at": 1}
