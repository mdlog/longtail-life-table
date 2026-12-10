"""Rows shaped like the API's documented examples -> liquidity path."""

import pytest

from longtail.adapters import build_events, dedupe, liquidity_flow, parse_ts, trade_flow
from longtail.lifecycle import LP_ADD, LP_REMOVE, SWAP, Params, classify

SOL = "So11111111111111111111111111111111111111112"
WBTC = "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"
TOKEN = "TokenMint111"
QUOTES = {SOL: "SOL"}
CURVE, AMM = "CurvePool", "AmmPool"
T0 = parse_ts("2026-11-01T00:00:00Z")


def trade(i, minutes, kind, sol, pool=CURVE, dex="pump-fun", price=60.0, other=SOL, anomalous=False):
    ts = T0 + minutes * 60
    iso = __import__("datetime").datetime.fromtimestamp(ts, __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    frm, to = (other, TOKEN) if kind == "buy" else (TOKEN, other)
    amt_from, amt_to = (sol, sol * 1e6) if kind == "buy" else (sol * 1e6, sol)
    return {
        "id": f"solana_{i}",
        "type": "trade",
        "attributes": {
            "pool_address": pool, "pool_dex": dex, "tx_hash": f"sig{i}", "block_timestamp": iso, "kind": kind,
            "from_token_address": frm, "to_token_address": to,
            "from_token_amount": str(amt_from), "to_token_amount": str(amt_to),
            "price_from_in_usd": str(price if kind == "buy" else price / 1e6),
            "price_to_in_usd": str(price / 1e6 if kind == "buy" else price),
            "volume_in_usd": str(sol * price), "is_anomalous": anomalous,
        },
    }


def lp(i, minutes, kind, sol, price=60.0):
    ts = T0 + minutes * 60
    iso = __import__("datetime").datetime.fromtimestamp(ts, __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "id": f"solana_lp{i}",
        "type": "liquidity_event",
        "attributes": {
            "tx_hash": f"lpsig{i}", "block_timestamp": iso, "kind": kind,
            "base_token_address": TOKEN, "base_token_amount": "1000", "quote_token_address": SOL,
            "quote_token_amount": str(sol), "base_token_price_in_usd": "0.0001", "quote_token_price_in_usd": str(price),
        },
    }


def flows(trades=(), lps=(), pool=AMM):
    return [trade_flow(r, TOKEN, QUOTES) for r in trades] + [liquidity_flow(r, pool, TOKEN, QUOTES, "pumpswap") for r in lps]


def test_timestamps_parse_in_both_documented_forms():
    assert parse_ts("2026-10-16T10:53:26Z") == 1792148006.0
    assert parse_ts("1796614627") == 1796614627.0 and parse_ts("2025-11-03T20:41:29.000Z") == 1762202489.0


def test_a_buy_adds_quote_and_a_sell_removes_it():
    buy = trade_flow(trade(1, 1, "buy", 2.0), TOKEN, QUOTES)
    sell = trade_flow(trade(2, 2, "sell", 0.5), TOKEN, QUOTES)
    assert (buy.kind, buy.dq, buy.price, buy.quote) == (SWAP, 2.0, 60.0, SOL)
    assert (sell.dq, sell.price) == (-0.5, 60.0)
    events, info = build_events([buy, sell], curve_pool=CURVE)
    assert [e.liq_after for e in events] == [120.0, 90.0]
    assert [e.dq_usd for e in events] == [120.0, -30.0]
    assert info["trades"] == 2 and info["unseen_inflow_usd"] == 0.0


def test_a_pair_without_a_quote_asset_counts_as_trading_but_not_as_liquidity():
    f = trade_flow(trade(1, 1, "buy", 0.01, other=WBTC, price=90_000.0), TOKEN, QUOTES)
    assert f.quote is None and f.dq == 0.0
    events, info = build_events([f], curve_pool=CURVE)
    assert events[0].kind == SWAP and events[0].liq_after == 0.0 and info["non_quote_trades"] == 1
    # the same trade once WBTC is on the quote list
    g = trade_flow(trade(1, 1, "buy", 0.01, other=WBTC, price=90_000.0), TOKEN, {**QUOTES, WBTC: "WBTC"})
    assert build_events([g], curve_pool=CURVE)[0][0].liq_after == pytest.approx(900.0)


def test_liquidity_is_revalued_when_the_quote_price_moves():
    events, _ = build_events(flows([trade(1, 1, "buy", 100.0, price=60.0), trade(2, 2, "buy", 1.0, price=50.0)]), curve_pool=CURVE)
    assert events[0].liq_after == 6000.0
    assert events[1].liq_after == pytest.approx(101 * 50.0)      # same units, lower SOL price


def test_migration_carries_the_curve_units_to_the_new_pool_when_no_deposit_row_exists():
    rows = [trade(1, 1, "buy", 85.0), trade(2, 30, "sell", 5.0, pool=AMM, dex="pumpswap"), trade(3, 31, "buy", 1.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert [round(e.liq_after) for e in events] == [5100, 4800, 4860]
    assert info["migrated"] and info["migration_deposit_observed"] is False
    assert info["final_units"] == {CURVE: 0.0, AMM: 81.0}


def test_migration_uses_the_deposit_row_when_there_is_one_and_does_not_count_it_twice():
    rows = [trade(1, 1, "buy", 85.0), trade(2, 30, "sell", 5.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows, [lp(1, 10, "add", 84.0)]), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert [e.kind for e in events] == [SWAP, LP_ADD, SWAP]
    assert [round(e.liq_after) for e in events] == [5100, 5040, 4740]
    assert info["migration_deposit_observed"] is True


def test_a_withdrawal_shows_as_a_liquidity_event_and_classifies_as_pulled():
    rows = [trade(1, 1, "buy", 85.0)] + [trade(10 + i, 60 * i, "buy" if i % 2 else "sell", 0.2, pool=AMM, dex="pumpswap") for i in range(1, 60)]
    events, info = build_events(flows(rows, [lp(1, 10, "add", 85.0), lp(2, 60 * 60, "remove", 84.5)]), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert events[-1].kind == LP_REMOVE and events[-1].liq_after < 100
    o = classify(T0, events, T0 + 10 * 86400, Params())
    assert o.ended and o.cause == "liquidity_pulled" and o.duration_s == pytest.approx(3600 * 60)


def test_quote_paid_out_that_was_never_seen_coming_in_is_recorded_not_hidden():
    rows = [trade(1, 5, "sell", 3.0, pool="ThirdPartyPool", dex="raydium")]
    events, info = build_events(flows(rows), curve_pool=CURVE)
    assert events[0].liq_after == 0.0 and info["unseen_inflow_usd"] == pytest.approx(180.0)
    assert info["lp_unobservable_pools"] == ["ThirdPartyPool"]


def test_gap_to_reported_balances_is_measured():
    events, info = build_events(flows([trade(1, 1, "buy", 10.0)]), curve_pool=CURVE, end_balances={CURVE: 12.0})
    assert info["gap_to_reported_usd"] == pytest.approx(120.0)


def test_rows_fetched_twice_count_once_and_order_is_stable():
    a, b = trade(1, 1, "buy", 1.0), trade(2, 1, "buy", 2.0)
    once = dedupe(flows([a, b]))
    assert dedupe(flows([b, a, a, b])) == once and len(once) == 2
