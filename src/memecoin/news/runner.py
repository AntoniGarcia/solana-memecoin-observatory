"""RSS, anuncios oficiales y promoción identificada; sin llaves ni compras."""

import argparse
import asyncio
import json
import math
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from ..config import load_config, load_env_file
from ..rpc.credits import BudgetExceeded
from ..wallets.decode import valid_address
from ..wallets.lock import collector_lock
from .parse import parse_feed, parse_official_page
from .store import NewsStore

SOURCES = {
    "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss",
    "solana_official": "https://solana.com/news",
    "dex_boosts": "https://api.dexscreener.com/token-boosts/latest/v1",
    "dex_profiles": "https://api.dexscreener.com/token-profiles/latest/v1",
}
_DEFAULT_SOURCE_KEYS = frozenset(SOURCES)
ALLOWED_HOSTS = {"www.coindesk.com", "coindesk.com", "solana.com", "api.dexscreener.com"}


def retry_delay(exc):
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 429:
        return 300
    value = exc.response.headers.get("Retry-After", "1800")
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            delay = 1800
    return max(1800, delay) if math.isfinite(delay) else 1800


async def fetch(client, store, cfg, url):
    """No follows redirects or arbitrary article links. Bounds decoded response size/time."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS or parsed.username:
        raise ValueError("origen HTTP no permitido")
    await asyncio.to_thread(store.charge, cfg)
    headers = await asyncio.to_thread(store.headers, url)
    async with asyncio.timeout(30), client.stream("GET", url, headers=headers) as response:
        if response.status_code == 304:
            return None, response.headers
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("redirect no permitido")
        chunks, size = [], 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > cfg.max_response_bytes:
                raise ValueError("respuesta demasiado grande")
            chunks.append(chunk)
        body = b"".join(chunks)
        await asyncio.to_thread(store.save_response, url, time.time(), body)
        return body, response.headers


async def collect(client, store, cfg):
    added, errors = 0, 0
    enabled = set(getattr(cfg, "enabled_sources", ()) or ())
    use_filter = bool(enabled) and frozenset(SOURCES) == _DEFAULT_SOURCE_KEYS
    for source, url in SOURCES.items():
        if use_filter and source not in enabled:
            continue
        if not await asyncio.to_thread(store.ready, url):
            continue
        try:
            body, headers = await fetch(client, store, cfg, url)
            now = time.time()
            if body is None:
                await asyncio.to_thread(store.clear_retry, url)
                await asyncio.to_thread(store.source_status, source, "not_modified")
                continue
            if source == "coindesk":
                events = parse_feed(body, source, now)
            elif source == "solana_official":
                events = parse_official_page(body, now)
            elif source == "dex_profiles":
                items = json.loads(body)
                if not isinstance(items, list):
                    raise ValueError("lista de perfiles inválida")
                events = [
                    {
                        "source": source,
                        "source_kind": "token_profile",
                        "mint": i["tokenAddress"],
                        "observed_at": now,
                        "published_at": now,
                        "promotion": False,
                        "link_status": "explicit_contract",
                        "external_id": i["tokenAddress"],
                    }
                    for i in items[:100]
                    if i.get("chainId") == "solana" and valid_address(i.get("tokenAddress", ""))
                ]
            else:
                items = json.loads(body)
                if not isinstance(items, list):
                    raise ValueError("lista de promociones inválida")
                events = [
                    {
                        "source": source,
                        "source_kind": "paid_promotion",
                        "mint": i["tokenAddress"],
                        "observed_at": now,
                        "published_at": None,
                        "promotion": True,
                        "link_status": "provider_contract",
                        "external_id": i["tokenAddress"],
                        "amount": i.get("amount"),
                        "total_amount": i.get("totalAmount"),
                    }
                    for i in items[:100]
                    if i.get("chainId") == "solana" and valid_address(i.get("tokenAddress", ""))
                ]
            for event in events:
                added += await asyncio.to_thread(store.save, event)
            # Cache only after parsing and durable save. A failed parse must retry the body.
            await asyncio.to_thread(store.cache, url, headers)
            await asyncio.to_thread(store.clear_retry, url)
            await asyncio.to_thread(store.source_status, source, "ok")
        except BudgetExceeded:
            await asyncio.to_thread(store.source_status, source, "budget_limit")
            return {"status": "budget_limit", "added": added, "errors": errors}
        except Exception as exc:
            errors += 1
            await asyncio.to_thread(store.defer, url, retry_delay(exc))
            detail = (
                f"HTTP_{exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else type(exc).__name__
            )
            await asyncio.to_thread(store.source_status, source, detail)
        await asyncio.sleep(1)
    for mint in await asyncio.to_thread(store.market_candidates, cfg.market_tokens_per_cycle):
        url = f"https://api.dexscreener.com/token-pairs/v1/solana/{mint}"
        if not await asyncio.to_thread(store.ready, url):
            continue
        try:
            body, _ = await fetch(client, store, cfg, url)
            pairs = json.loads(body) if body else []
            if not isinstance(pairs, list):
                raise ValueError("lista de mercados inválida")
            pairs = [
                p
                for p in pairs
                if p.get("chainId") == "solana" and p.get("baseToken", {}).get("address") == mint
            ]
            await asyncio.to_thread(store.save_market, mint, time.time(), pairs)
            await asyncio.to_thread(store.clear_retry, url)
            await asyncio.to_thread(store.source_status, "dex_market", "ok")
        except BudgetExceeded:
            return {"status": "budget_limit", "added": added, "errors": errors}
        except Exception as exc:
            errors += 1
            await asyncio.to_thread(store.defer, url, retry_delay(exc))
            await asyncio.to_thread(store.source_status, "dex_market", type(exc).__name__)
        await asyncio.sleep(1)
    return {"status": "cycle_complete", "added": added, "errors": errors}


async def run(args, cfg, store):
    from ..operations.control import sleep_or_stop, stopping

    async with httpx.AsyncClient(
        timeout=20,
        follow_redirects=False,
        headers={"User-Agent": "MemecoinResearch/0.1 (RSS observation)"},
    ) as client:
        while not stopping(args.stop_file):
            result = await collect(client, store, cfg.news)
            print(
                json.dumps({"at": time.time()} | result | await asyncio.to_thread(store.status)),
                flush=True,
            )
            if args.command == "collect" or await sleep_or_stop(
                cfg.news.poll_interval_s, args.stop_file
            ):
                break


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="config/default.toml")
    ap.add_argument("--env-file")
    ap.add_argument("--stop-file")
    ap.add_argument("command", choices=("collect", "watch", "status"))
    args = ap.parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file)
    cfg = load_config(args.config)
    store = NewsStore(cfg.news.state_path)
    if args.command == "status":
        print(json.dumps(store.status(), indent=2))
        return 0
    with collector_lock(cfg.news.state_path):
        asyncio.run(run(args, cfg, store))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
