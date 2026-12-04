"""Pruebas offline de contabilidad, pérdidas de cobertura y sesgo temporal."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from memecoin.config import WalletConfig, load_config
from memecoin.rpc.credits import BudgetExceeded, CreditAccountant
from memecoin.rpc.persistent import PersistentCreditAccountant
from memecoin.wallets.decode import ALPHABET, PUMP, decode_transaction
from memecoin.wallets.experiment import PaperPolicy, compare, simulate
from memecoin.wallets.monitor import RunCreditLimit, collect_once, scan_wallet
from memecoin.wallets.ranking import SelectionPolicy, freeze_cohort, score_wallet
from memecoin.wallets.store import ResearchStore


def b58(raw):
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, digit = divmod(n, 58)
        out = ALPHABET[digit] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


WALLET = b58(bytes([7]) * 32)
WALLET2 = b58(bytes([8]) * 32)
MINT = b58(bytes([9]) * 32)


def transaction(side="BUY", signature="sig", block_time=100):
    rent = 2_039_280
    buy = side == "BUY"
    pre_tokens, post_tokens = (0, 100) if buy else (100, 0)
    pre_sol = 10_000_000_000
    cash = -1_000_000_000 if buy else 1_200_000_000
    rent_change = rent if buy else -rent
    instruction = "66063d1201daebea" if buy else "33e685a4017f83ad"

    def balance(amount):
        return {
            "accountIndex": 1,
            "mint": MINT,
            "owner": WALLET,
            "uiTokenAmount": {"amount": str(amount), "decimals": 6},
        }

    return {
        "slot": block_time,
        "blockTime": block_time,
        "transaction": {
            "signatures": [signature],
            "message": {
                "accountKeys": [
                    {"pubkey": WALLET, "signer": True},
                    {"pubkey": "ata", "signer": False},
                    {"pubkey": PUMP, "signer": False},
                ],
                "instructions": [
                    {
                        "programId": PUMP,
                        "accounts": [WALLET, "ata"],
                        "data": b58(bytes.fromhex(instruction) + bytes(16)),
                    }
                ],
            },
        },
        "meta": {
            "err": None,
            "fee": 5000,
            "preBalances": [pre_sol, 0 if buy else rent, 1],
            "postBalances": [pre_sol + cash - 5000 - rent_change, rent if buy else 0, 1],
            "preTokenBalances": [] if buy else [balance(pre_tokens)],
            "postTokenBalances": [balance(post_tokens)] if buy else [],
            "innerInstructions": [],
        },
    }


@pytest.mark.parametrize(("side", "cash"), [("BUY", -1_000_005_000), ("SELL", 1_199_995_000)])
def test_swap_balances_include_fees_but_neutralize_ATA_rent(side, cash):
    event = decode_transaction(transaction(side), WALLET, "sig", 105)
    assert event["action"] == side
    assert event["quote_delta_lamports"] == cash
    assert event["observed_at"] == 105 and event["block_time"] == 100


def test_transfer_is_not_a_free_profitable_purchase():
    tx = transaction()
    tx["transaction"]["message"]["instructions"] = []
    tx["meta"]["postBalances"][0] += 1_000_000_000
    event = decode_transaction(tx, WALLET, "sig", 105)
    assert event["action"] == "TRANSFER_IN"
    assert event["quote_delta_lamports"] == -5000


def test_unrelated_program_cannot_spoof_a_buy_discriminator():
    tx = transaction()
    tx["transaction"]["message"]["instructions"][0]["programId"] = "spoof"
    tx["meta"]["logMessages"] = ["Program log: Instruction: Buy"]
    assert decode_transaction(tx, WALLET, "sig", 105)["action"] == "UNKNOWN"


@pytest.mark.parametrize("discriminator", ["b817ee6167c5d33d", "c2ab1c46684d5b2f"])
def test_SOL_buy_v2_discriminators_from_published_IDL(discriminator):
    tx = transaction()
    tx["transaction"]["message"]["instructions"][0]["data"] = b58(
        bytes.fromhex(discriminator) + bytes(16)
    )
    assert decode_transaction(tx, WALLET, "sig", 105)["action"] == "BUY"


def test_failed_transaction_does_not_emit_a_buy():
    tx = transaction()
    tx["meta"]["err"] = {"InstructionError": [0, "Custom"]}
    event = decode_transaction(tx, WALLET, "sig", 105)
    assert event["action"] == "FAILED"
    assert event["quote_delta_lamports"] == -5000


def test_multiple_token_route_and_unknown_owners_are_explicit():
    tx = transaction()
    second = copy.deepcopy(tx["meta"]["postTokenBalances"][0])
    second["mint"] = "USDC"
    tx["meta"]["postTokenBalances"].append(second)
    assert decode_transaction(tx, WALLET, "sig", 105)["action"] == "UNKNOWN"
    tx = transaction()
    del tx["meta"]["postTokenBalances"][0]["owner"]
    assert decode_transaction(tx, WALLET, "sig", 105)["reason"] == "token_owner_missing"


def test_incoming_inventory_cannot_be_sold_with_zero_cost_basis():
    tx = transaction()
    tx["transaction"]["message"]["instructions"] = []
    tx["meta"]["postBalances"][0] += 1_000_000_000
    transfer = decode_transaction(tx, WALLET, "in", 110)
    sale = decode_transaction(transaction("SELL", block_time=700), WALLET, "out", 710)
    result = score_wallet([transfer, sale])
    assert not result["eligible"]
    assert result["round_trips"] == 0 and result["realised_net_sol"] == 0


def test_realized_PNL_requires_complete_round_trip_and_counts_open_risk():
    buy = decode_transaction(transaction(block_time=100), WALLET, "buy", 105)
    sale = decode_transaction(transaction("SELL", block_time=700), WALLET, "sell", 705)
    result = score_wallet([sale, buy], SelectionPolicy(1, 1, 300))
    assert result["realised_net_sol"] == pytest.approx(0.19999)
    assert result["median_hold_s"] == 600
    assert "net_result_not_robust" in result["reasons"]  # una sola operación no basta
    result = score_wallet([buy])
    assert result["open_loss_bound_sol"] == pytest.approx(1.000005)
    assert not result["eligible"]


def test_persistent_credits_survive_restart_and_share_global_limit(tmp_path):
    path = tmp_path / "credits.db"
    first = PersistentCreditAccountant(path, monthly_limit=10, reserve_pct=0)
    first.charge("getTransaction", n=7, category="wallets")
    second = PersistentCreditAccountant(path, monthly_limit=10, reserve_pct=0)
    assert second.available == 3
    second.charge("getMultipleAccounts", n=3, category="tracking")
    with pytest.raises(BudgetExceeded):
        first.charge("getTransaction", category="wallets")
    assert first.available == 0


def test_wallet_daily_limit_does_not_block_listener(tmp_path):
    credits = PersistentCreditAccountant(tmp_path / "credits.db", wallet_daily_limit=2)
    credits.charge("getTransaction", n=2, category="wallets")
    with pytest.raises(BudgetExceeded):
        credits.charge("getTransaction", category="wallets")
    credits.charge("getMultipleAccounts", category="tracking")
    assert credits.stats()["credits_spent"] == 3


def test_parallel_accountants_cannot_overspend(tmp_path):
    path = tmp_path / "credits.db"
    instances = [PersistentCreditAccountant(path, monthly_limit=5, reserve_pct=0) for _ in range(2)]

    def spend(index):
        try:
            instances[index % 2].charge("getTransaction", category="wallets")
            return 1
        except BudgetExceeded:
            return 0

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(spend, range(20))) == 5


async def test_run_limit_counts_attempts_and_preserves_global_balance():
    global_budget = CreditAccountant()
    limited = RunCreditLimit(global_budget, 2)
    await limited.charge_async("getTransaction")
    await limited.charge_async("getTransaction")
    with pytest.raises(BudgetExceeded):
        await limited.charge_async("getTransaction")
    assert global_budget.stats()["credits_spent"] == 2


class FakeRpc:
    def __init__(self, pages, transactions=None):
        self.pages = iter(pages)
        self.requests = []
        self.transactions = transactions or {}

    async def get_signatures_for_address(self, wallet, **options):
        self.requests.append(options)
        return next(self.pages)

    async def get_transaction(self, signature):
        value = self.transactions.get(signature)
        if isinstance(value, Exception):
            raise value
        return value


def research(tmp_path):
    store = ResearchStore(tmp_path / "research.db")
    store.add_wallet(WALLET, "test", 30, 20)
    return store


async def test_pagination_restart_never_advances_head_before_all_pages(tmp_path):
    store = research(tmp_path)
    cfg = WalletConfig(page_size=2, pages_per_cycle=1)
    page = [
        {"signature": "new", "slot": 3, "blockTime": None},
        {"signature": "middle", "slot": 2, "blockTime": None},
    ]
    await scan_wallet(FakeRpc([page]), store, cfg, store.wallets()[0])
    reopened = ResearchStore(store.path)
    state = reopened.wallets()[0]["state"]
    assert state["before"] == "middle" and not state.get("cursor")
    rpc = FakeRpc([[{"signature": "old", "slot": 1, "blockTime": None}]])
    await scan_wallet(rpc, reopened, cfg, reopened.wallets()[0])
    assert rpc.requests[0]["before"] == "middle"
    assert reopened.wallets()[0]["state"]["cursor"] == "new"
    assert len(reopened.pending(10, 5)) == 3


async def test_transient_null_retried_and_duplicate_signatures_not_duplicated(tmp_path):
    store = research(tmp_path)
    item = {"signature": "s", "slot": 1, "blockTime": None}
    store.save_page(WALLET, [item, item], {}, 0)
    cfg = WalletConfig()
    await collect_once(FakeRpc([[]]), store, cfg, force=True)
    assert store.pending(10, 5)[0]["attempts"] == 1
    await collect_once(FakeRpc([[]], {"s": transaction()}), store, cfg, force=True)
    assert store.status()["transactions"] == {"complete": 1}
    assert len(store.events()) == 1


async def test_budget_exhaustion_keeps_transaction_pending(tmp_path):
    store = research(tmp_path)
    store.save_page(WALLET, [{"signature": "s", "slot": 1}], {}, 0)
    result = await collect_once(
        FakeRpc([[]], {"s": BudgetExceeded()}), store, WalletConfig(), force=True
    )
    assert result["status"] == "budget_limit"
    assert store.pending(10, 5)[0]["attempts"] == 0


def price(timestamp, complete=False, sol=40_000_000_000):
    return (
        timestamp,
        {
            "event_type": "token_price",
            "mint": MINT,
            "t_wall_ns": int(timestamp * 1e9),
            "price_ok": True,
            "slot": int(timestamp),
            "curve_owner": PUMP,
            "curve_quote_currency": "SOL",
            "curve_complete": complete,
            "curve_virtual_token_reserves": 1_000_000_000_000_000,
            "curve_virtual_sol_reserves": sol,
            "curve_real_token_reserves": 500_000_000_000_000,
            "curve_real_sol_reserves": 10_000_000_000,
        },
    )


def test_paper_uses_price_after_detection_and_never_copies_original_fill():
    policy = PaperPolicy(hold_s=60, latency_s=3)
    prices = {MINT: [price(101), price(110), price(180, sol=50_000_000_000)]}
    result = simulate({MINT: 105}, prices, 200, policy)
    assert result["entries"] == 1 and result["closed"] == 1
    assert result["trades"][0]["entry_at"] == 110
    assert result["trades"][0]["exit_at"] == 180


def test_missing_or_migrated_exit_is_open_loss_not_dropped_winner_bias():
    policy = PaperPolicy(hold_s=60)
    prices = {MINT: [price(110), price(180, complete=True), price(190)]}
    result = simulate({MINT: 105}, prices, 200, policy)
    assert result["open_unobservable"] == 1
    assert result["closed"] == 0
    assert result["pnl_lower_bound_sol"] == pytest.approx(-0.010005)


def test_capital_and_simultaneous_position_limits():
    policy = PaperPolicy(hold_s=60, max_positions=1)
    prices = {"a": [price(110)], "b": [price(115)]}
    result = simulate({"a": 105, "b": 106}, prices, 200, policy)
    assert result["entries"] == 1
    assert result["skipped"]["capital_or_position_limit"] == 1


def test_unverified_currency_and_missing_slot_cannot_fill():
    for key, value in (("slot", None), ("curve_quote_currency", "NON_SOL")):
        observation = price(110)
        observation[1][key] = value
        result = simulate({MINT: 105}, {MINT: [observation]}, 200, PaperPolicy())
        assert result["entries"] == 0


def test_combined_arm_waits_until_both_filters_and_wallet_signal_are_available(tmp_path):
    events = [
        {"event_type": "token_launch", "mint": MINT, "t_wall_ns": 100 * 10**9},
        {
            "event_type": "token_metadata",
            "mint": MINT,
            "t_wall_ns": 120 * 10**9,
            "metadata_decision": "PASS",
        },
        {
            "event_type": "token_screening",
            "mint": MINT,
            "t_wall_ns": 130 * 10**9,
            "rules_decision": "PASS",
        },
        price(115)[1],
        price(135)[1],
        price(180)[1],
        price(200)[1],
    ]
    (tmp_path / "2026-09-08.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    cohort = {"name": "frozen", "evaluation_not_before": 100, "wallets": [{"wallet": WALLET}]}
    wallet_event = {
        "wallet": WALLET,
        "mint": MINT,
        "action": "BUY",
        "block_time": 105,
        "observed_at": 110,
    }
    result = compare(tmp_path, [wallet_event], cohort, 100, 210, PaperPolicy(hold_s=60))
    assert result["arms"]["wallets"]["trades"][0]["signal_at"] == 110
    assert result["arms"]["combined"]["trades"][0]["signal_at"] == 130
    assert result["arms"]["filters"]["trades"][0]["signal_at"] == 130
    with pytest.raises(ValueError):
        compare(tmp_path, [wallet_event], cohort, 90, 210)


def test_historical_download_is_not_a_live_signal(tmp_path):
    launch = {"event_type": "token_launch", "mint": MINT, "t_wall_ns": 100 * 10**9}
    (tmp_path / "2026-09-08.jsonl").write_text(json.dumps(launch), encoding="utf-8")
    cohort = {"name": "frozen", "evaluation_not_before": 100, "wallets": [{"wallet": WALLET}]}
    old = {"wallet": WALLET, "mint": MINT, "action": "BUY", "block_time": 50, "observed_at": 110}
    result = compare(tmp_path, [old], cohort, 100, 210)
    assert result["arms"]["wallets"]["signals"] == 0


def test_no_eligible_wallets_cannot_be_frozen_as_profitable(tmp_path):
    with pytest.raises(ValueError, match="ninguna wallet"):
        freeze_cohort(research(tmp_path), "first", 100)


def test_checkpoint_environment_override_preserves_numeric_types(monkeypatch):
    monkeypatch.setenv("MEMECOIN__TRACKING__CHECKPOINTS_MIN", "1,5,60")
    cfg = load_config()
    assert cfg.tracking.checkpoints() == [("t1m", 1.0), ("t5m", 5.0), ("t1h", 60.0)]


def test_invalid_limits_fail_before_network():
    with pytest.raises(ValueError):
        replace(WalletConfig(), max_wallets=21)
    with pytest.raises(ValueError):
        PaperPolicy(fee_bps=-1)


def test_collector_lock_rejects_second_instance_and_releases(tmp_path):
    from memecoin.wallets.lock import collector_lock

    with collector_lock(tmp_path / "db"):
        with pytest.raises(ValueError, match="activa"), collector_lock(tmp_path / "db"):
            pass
    with collector_lock(tmp_path / "db"):
        pass


def test_curve_provenance_separates_SOL_USDC_and_unknown_layouts():
    import base64

    from memecoin.tracking.curve import BONDING_CURVE_DISCRIMINATOR, curve_provenance

    raw = BONDING_CURVE_DISCRIMINATOR + bytes(107)
    account = {"owner": PUMP, "data": [base64.b64encode(raw).decode(), "base64"]}
    assert curve_provenance(account)["curve_quote_currency"] == "SOL"
    account["data"][0] = base64.b64encode(raw[:83] + bytes([7]) * 32).decode()
    assert curve_provenance(account)["curve_quote_currency"] == "NON_SOL"
    account["data"][0] = base64.b64encode(bytes(49)).decode()
    assert curve_provenance(account)["curve_quote_currency"] == "UNKNOWN"
    extended = raw + (42).to_bytes(8, "little") + bytes(43)
    account["data"][0] = base64.b64encode(extended).decode()
    assert curve_provenance(account)["curve_creator_fee_bps"] == 42
    assert curve_provenance(account)["curve_quote_currency"] == "SOL"
    v206 = extended + (477_063_529).to_bytes(8, "little") + bytes(32)
    account["data"][0] = base64.b64encode(v206).decode()
    assert len(v206) == 206
    assert curve_provenance(account)["curve_quote_currency"] == "SOL"
    assert curve_provenance(account)["curve_creator_fee_bps"] == 42
    for payload in (bytes(166), extended + b"x", extended[:123] + bytes([2]) + extended[124:]):
        account["data"][0] = base64.b64encode(payload).decode()
        assert curve_provenance(account)["curve_quote_currency"] == "UNKNOWN"
    account["data"][0] = base64.b64encode(extended).decode()
    assert curve_provenance(account | {"owner": "other"})["curve_quote_currency"] == "UNKNOWN"


async def test_RPC_retains_slots_and_requests_parsed_versioned_transactions():
    import httpx

    from memecoin.rpc.client import SolanaRpcClient

    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        result = {"context": {"slot": 123}, "value": [None]} if len(requests) == 1 else None
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    rpc = SolanaRpcClient("https://rpc.invalid", rate_rps=1000)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        rpc._client = client
        accounts, slots = await rpc.get_multiple_accounts_with_context([MINT])
        assert accounts == [None] and slots == [123]
        assert await rpc.get_transaction("sig") is None
    assert requests[1]["params"][1] == {
        "encoding": "jsonParsed",
        "commitment": "finalized",
        "maxSupportedTransactionVersion": 1,
    }
    assert rpc.stats()["credits_by_category"] == {"tracking": 1, "wallets": 1}


@pytest.mark.parametrize("version", ["legacy", 0, 1])
async def test_rpc_parsed_transaction_versions_preserve_swap_balances(version):
    import httpx

    from memecoin.rpc.client import SolanaRpcClient

    tx = transaction() | {"version": version}

    def handle(request):
        body = json.loads(request.content)
        assert body["params"][1]["maxSupportedTransactionVersion"] == 1
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": tx})

    rpc = SolanaRpcClient("https://rpc.invalid", rate_rps=1000)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        rpc._client = client
        result = await rpc.get_transaction("sig")
    event = decode_transaction(result, WALLET, "sig", 105)
    assert event["action"] == "BUY"
    assert event["quote_delta_lamports"] == -1_000_005_000
    assert event["token_delta_raw"] == 100


def test_pending_work_is_shared_between_wallets(tmp_path):
    store = research(tmp_path)
    store.add_wallet(WALLET2, "test", 30, 20)
    store.save_page(WALLET, [{"signature": str(i), "slot": i} for i in range(10)], {}, 0)
    store.save_page(WALLET2, [{"signature": "other", "slot": 100}], {}, 0)
    assert {row["wallet"] for row in store.pending(2, 5)} == {WALLET, WALLET2}


async def test_backlog_pauses_new_pages_until_transactions_are_downloaded(tmp_path):
    store = research(tmp_path)
    store.save_page(WALLET, [{"signature": str(i), "slot": i} for i in range(3)], {}, 0)
    rpc = FakeRpc([], {"0": transaction()})
    result = await collect_once(rpc, store, WalletConfig(transactions_per_cycle=1), force=True)
    assert not rpc.requests
    assert result["completed"] == 1


def test_env_file_never_executes_shell_and_keeps_existing_overrides(tmp_path, monkeypatch):
    from memecoin.config import load_env_file

    path = tmp_path / ".env"
    path.write_text(
        'MEMECOIN__ENV="research"\nMEMECOIN__RPC__URL=https://rpc.invalid/?x=$(echo)\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("MEMECOIN__ENV", "existing")
    monkeypatch.delenv("MEMECOIN__RPC__URL", raising=False)
    load_env_file(str(path))
    cfg = load_config()
    assert cfg.env == "existing" and cfg.rpc.url.endswith("$(echo)")
