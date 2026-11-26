"""Pruebas integrales v2: prefiltro t=0, screening total-supply, simulador AMM y wallets."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pyarrow.parquet as pq
import pytest

from memecoin.config import NewsConfig, TrackingConfig
from memecoin.filters.prefilter import (
    DECISION_PASS,
    DECISION_REJECT,
    REASON_CLONER_URI_HOST,
    REASON_MAYHEM_MODE,
    REASON_SERIAL_FAILED_CREATOR,
    CreatorTracker,
    PrefilterThresholds,
    evaluate_launch,
)
from memecoin.news.runner import SOURCES, collect
from memecoin.news.store import NewsStore
from memecoin.screening import rules as R
from memecoin.screening.onchain import OnchainScreener, ScreeningRequest
from memecoin.storage.compact import compact_file
from memecoin.tracking.curve import CurveState, quote_buy, quote_sell
from memecoin.wallets.decode import decode_transaction
from memecoin.wallets.experiment import PaperPolicy, simulate
from memecoin.wallets.ranking import SelectionPolicy, score_wallet
from test_screening import CURVA, SUPPLY
from test_screening import FakeRpc as FakeScreenRpc
from test_tracker import FakeRpc as FakeTrackRpc
from test_tracker import _tracker
from test_wallets import MINT, WALLET, b58, price, research, transaction


def test_prefilter_rejects_mayhem_cloners_and_serial_failed_creators(tmp_path):
    tracker = CreatorTracker(tmp_path / "creators.sqlite3")
    creator = "SerialDeployer11111111111111111111111111111"
    for i in range(3):
        pl, pg = tracker.record_launch(f"m{i}", creator)
        ev = {
            "uri": "https://ipfs.io/ipfs/QmOk",
            "raw": {"solAmount": 0.5, "vSolInBondingCurve": 30.5, "is_mayhem_mode": False},
        }
        v = evaluate_launch(ev, prior_launches=pl, prior_graduations=pg)
        assert v.decision == DECISION_PASS

    pl, pg = tracker.record_launch("m3", creator)
    v_serial = evaluate_launch(
        {"uri": "https://ipfs.io/ipfs/QmOk", "raw": {"solAmount": 0.5, "vSolInBondingCurve": 30.5}},
        prior_launches=pl,
        prior_graduations=pg,
    )
    assert v_serial.decision == DECISION_REJECT
    assert REASON_SERIAL_FAILED_CREATOR in v_serial.reasons

    # Si el creador gradúa un token y alcanza >=10% de tasa, se rehabilita como creador probado.
    assert tracker.record_migration("m0") is True
    assert tracker.flush() == 1
    reloaded = CreatorTracker(tmp_path / "creators.sqlite3")
    pl2, pg2 = reloaded.get_prior(creator)
    assert (pl2, pg2) == (4, 1)
    v_proven = evaluate_launch(
        {
            "uri": "https://metadata.j7tracker.io/x",
            "raw": {"solAmount": 0.0, "vSolInBondingCurve": 30.0},
        },
        PrefilterThresholds(),
        prior_launches=pl2,
        prior_graduations=pg2,
    )
    assert v_proven.proven_creator is True
    assert v_proven.decision == DECISION_PASS

    # Mayhem mode y dominios clonadores se rechazan para creadores sin historial.
    v_bad = evaluate_launch(
        {
            "uri": "https://metadata.j7tracker.io/abc",
            "raw": {"solAmount": 0.5, "vSolInBondingCurve": 30.5, "is_mayhem_mode": True},
        }
    )
    assert v_bad.decision == DECISION_REJECT
    assert REASON_MAYHEM_MODE in v_bad.reasons
    assert REASON_CLONER_URI_HOST in v_bad.reasons


async def test_screening_v2_uses_total_supply_avoiding_small_holder_saturation():
    # 4 compradores con 1% del supply total cada uno (4% total, pero 100% del circulante).
    # Antes fallaba por saturación (top10/circ == 1.0 > 0.30); ahora pasa limpiamente.
    per_buyer = SUPPLY // 100
    curve_amt = SUPPLY - 4 * per_buyer
    rpc = FakeScreenRpc(
        largest=[
            {"address": "ata_curva", "amount": str(curve_amt)},
            *[{"address": f"ata_{i}", "amount": str(per_buyer)} for i in range(4)],
        ],
        owners={"ata_curva": CURVA, **{f"ata_{i}": f"owner_{i}" for i in range(4)}},
    )
    res = await OnchainScreener(rpc).screen(ScreeningRequest("MintHealthy", CURVA))
    assert res["conc_saturado"] is True
    assert res["top10_pct_by_owner"] == pytest.approx(1.0)
    assert res["top10_pct_total_supply"] == pytest.approx(0.04)
    assert res["top1_pct_total_supply"] == pytest.approx(0.01)
    assert res["rules_decision"] == R.DECISION_PASS

    # Una sola ballena con 12% del supply total (> 8% max_top1_total_pct) sí falla.
    whale = int(SUPPLY * 0.12)
    rpc_whale = FakeScreenRpc(
        largest=[
            {"address": "ata_curva", "amount": str(SUPPLY - whale)},
            {"address": "ata_whale", "amount": str(whale)},
        ],
        owners={"ata_curva": CURVA, "ata_whale": "whale"},
    )
    res_w = await OnchainScreener(rpc_whale).screen(ScreeningRequest("MintWhale", CURVA))
    assert res_w["rules_decision"] == R.DECISION_FAIL
    assert R.R_CONCENTRATION in res_w["rules_reasons"]


async def test_fast_tracking_and_subminute_checkpoints():
    cfg = TrackingConfig(checkpoints_min=(1, 5), fast_checkpoints_min=(0.25, 0.5, 2))
    assert cfg.fast_checkpoints() == [("t15s", 0.25), ("t30s", 0.5), ("t2m", 2.0)]
    rpc = FakeTrackRpc()
    tracker, _ = _tracker(rpc, checkpoints_min=(1, 5), fast_checkpoints_min=(0.25, 0.5))
    assert tracker.track("MintFast", "CurvaFast") is True
    assert tracker.stats()["tracking_pendientes"] == 2
    assert tracker.track_fast("MintFast") is True
    assert tracker.stats()["tracking_pendientes"] == 4
    # Idempotente por mint
    assert tracker.track_fast("MintFast") is False


def test_streaming_parquet_compaction_in_small_batches(tmp_path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    src = raw_dir / "2026-10-05.jsonl"
    rows = [
        {
            "schema_version": 1,
            "policy_version": "metadata-v1",
            "run_id": "r",
            "seq": i,
            "source": "pumpportal",
            "event_type": "token_launch",
            "t_mono_ns": i,
            "t_wall_ns": 1_790_000_000_000_000_000 + i,
            "mint": f"Mint{i}",
            "prefilter_decision": "PASS",
            "prefilter_reasons": [],
            "is_mayhem_mode": False,
            "dev_sol_amount": 0.25,
            "raw": {"mint": f"Mint{i}"},
        }
        for i in range(7)
    ]
    src.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    res = compact_file(src, tmp_path / "parquet", batch_size=2)
    assert res["status"] == "ok" and res["rows"] == 7
    tbl = pq.read_table(tmp_path / "parquet/date=2026-10-05/events.parquet")
    assert tbl.num_rows == 7
    assert tbl.to_pylist()[0]["prefilter_decision"] == "PASS"


def test_counterfactual_amm_sell_redeems_when_real_sol_is_zero_and_releases_expired_slots():
    # Curva inicial: compra y venta inmediata sin otros participantes pierde sólo comisiones (~2%).
    state = CurveState(
        virtual_token_reserves=1_073_000_000_000_000,
        virtual_sol_reserves=30_000_000_000,
        real_token_reserves=793_100_000_000_000,
        real_sol_reserves=0,
        token_total_supply=1_000_000_000_000_000,
        complete=False,
    )
    buy_q = quote_buy(state, 0.01, fee_bps=125)
    sell_q = quote_sell(state, buy_q["tokens_out"], fee_bps=125)
    assert 0.0097 < sell_q["sol_out"] < 0.0098

    # En `simulate`: aunque `curve_real_sol_reserves` caiga a 0 a la salida, cierra sobre 30 SOL.
    policy = PaperPolicy(hold_s=60, latency_s=3, max_positions=1)
    exit_zero_real = price(180, sol=30_000_000_000)
    exit_zero_real[1]["curve_real_sol_reserves"] = 0
    exit_zero_real[1]["curve_virtual_token_reserves"] = 1_073_000_000_000_000
    res = simulate({MINT: 105}, {MINT: [price(110), exit_zero_real]}, 300, policy)
    assert res["closed"] == 1 and res["open_unobservable"] == 0
    assert -0.006 < res["realised_net_sol"] < 0

    # Si una operación queda realmente sin salida observable, bloquea durante su ventana pero
    # libera la plaza una vez expirada (t > entry + hold + latency + max_quote_wait).
    prices_lock = {
        "m1": [price(110)],  # sin salida -> expira en 110 + 60 + 3 + 120 = 293
        "m2": [price(400), price(470, sol=50_000_000_000)],
    }
    res2 = simulate({"m1": 105, "m2": 395}, prices_lock, 600, policy)
    assert res2["entries"] == 2
    assert res2["open_unobservable"] == 1 and res2["closed"] == 1


def test_v2_dynamic_policy_partial_tp_stop_loss_and_graduation_exit():
    policy = PaperPolicy.v2_dynamic()  # hold=600, TP 50%@2x, SL -35%, allow_graduation_exit=True
    # Caso 1: Graduación durante la ventana -> se cierra como ganadora conservadora, no -100%.
    res_grad = simulate(
        {MINT: 100},
        {MINT: [price(105, sol=35_000_000_000), price(200, complete=True)]},
        1000,
        policy,
    )
    assert res_grad["closed"] == 1
    assert res_grad["trades"][0]["exit_reason"] == "graduated_curve"
    assert res_grad["realised_net_sol"] > 0.015

    # Caso 2: Mayhem mode nunca entra.
    mayhem_obs = price(105)
    mayhem_obs[1]["is_mayhem_mode"] = True
    assert simulate({MINT: 100}, {MINT: [mayhem_obs]}, 1000, policy)["entries"] == 0


def test_wallet_decoder_accepts_jupiter_and_ranking_isolates_spam_airdrops(tmp_path):
    tx = transaction("BUY", signature="jup_buy", block_time=100)
    tx["transaction"]["message"]["instructions"] = [
        {
            "programId": "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4",
            "accounts": ["vault_a", "vault_b"],
            "data": "11111111",
        }
    ]
    ev = decode_transaction(tx, WALLET, "jup_buy", 105)
    assert ev["action"] == "BUY"

    # Un airdrop spam en otro mint NO descalifica una wallet con 20 ciclos limpios en 2 semanas.
    events = []
    for i in range(20):
        t0 = 1_790_000_000 + (i // 10) * 7 * 86400 + (i % 10) * 1000
        m = b58(bytes([10 + i]) * 32)
        b_tx = transaction("BUY", signature=f"b{i}", block_time=t0)
        b_tx["meta"]["postTokenBalances"][0]["mint"] = m
        s_tx = transaction("SELL", signature=f"s{i}", block_time=t0 + 600)
        s_tx["meta"]["preTokenBalances"][0]["mint"] = m
        events.append(decode_transaction(b_tx, WALLET, f"b{i}", t0 + 5))
        events.append(decode_transaction(s_tx, WALLET, f"s{i}", t0 + 605))

    spam_tx = transaction("BUY", signature="spam_airdrop", block_time=1_790_000_500)
    spam_tx["transaction"]["message"]["instructions"] = []
    spam_tx["meta"]["postBalances"][0] += 1_000_000_000  # gross == 0 -> TRANSFER_IN
    spam_tx["meta"]["postTokenBalances"][0]["mint"] = b58(bytes([99]) * 32)
    events.append(decode_transaction(spam_tx, WALLET, "spam_airdrop", 1_790_000_505))

    scored = score_wallet(events, SelectionPolicy())
    assert scored["round_trips"] == 20
    assert scored["contaminated_mints"] == 1
    assert scored["eligible"] is True

    # Y `redecode_all()` actualiza transacciones guardadas en SQLite sin red.
    store = research(tmp_path)
    store.save_page(WALLET, [{"signature": "jup_buy", "slot": 100}], {}, 100)
    store.save_transaction(WALLET, "jup_buy", tx, {"action": "UNKNOWN"})
    summary = store.redecode_all()
    assert summary["updated"] == 1 and summary["actions"] == {"BUY": 1}


async def test_news_dex_profiles_and_enabled_sources_filter(tmp_path, monkeypatch):
    monkeypatch.setattr("memecoin.news.runner.asyncio.sleep", AsyncMock())
    store = NewsStore(tmp_path / "news.db")
    cfg = replace(
        NewsConfig(), enabled_sources=("dex_profiles", "coindesk"), market_tokens_per_cycle=0
    )
    called_urls = []

    def handler(req):
        url = str(req.url)
        called_urls.append(url)
        if url == SOURCES["dex_profiles"]:
            return httpx.Response(200, json=[{"chainId": "solana", "tokenAddress": MINT}])
        return httpx.Response(
            200,
            content=b"<rss><channel><item><guid>1</guid><title>T</title><link>https://a.co</link></item></channel></rss>",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await collect(client, store, cfg)
    assert res["errors"] == 0 and res["added"] == 2
    assert SOURCES["solana_official"] not in called_urls
    prof = next(e for e in store.events() if e["source"] == "dex_profiles")
    assert prof["promotion"] is False and prof["link_status"] == "explicit_contract"
