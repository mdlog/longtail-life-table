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
    return [trade_flow(r, TOKEN, QUOTES) for r in trades] + [liquidity_flow(r, pool, TOKEN, QUOTES) for r in lps]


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


def test_a_deposit_row_on_the_destination_pool_counts_on_top_of_the_carried_units():
    # The move from the curve has no row of its own; a deposit row at the same moment is someone else's money.
    rows = [trade(1, 1, "buy", 85.0), trade(2, 30, "sell", 5.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows, [lp(1, 10, "add", 84.0)]), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert [e.kind for e in events] == [SWAP, LP_ADD, SWAP]
    assert [round(e.liq_after) for e in events] == [5100, 10140, 9840]
    assert info["migration_deposit_observed"] is True and info["carried_units"] == 85.0


def test_a_curve_row_in_the_second_the_curve_completed_is_counted_before_the_move():
    # the destination's row sorts first by id, but the curve's last buy came before the move
    rows = [trade(5, 1, "buy", 80.0), trade(1, 10, "buy", 1.0, pool=AMM, dex="pumpswap"), trade(9, 10, "buy", 5.0)]
    events, info = build_events(flows(rows), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert info["carried_units"] == 85.0
    assert info["final_units"] == {CURVE: 0.0, AMM: 86.0}
    assert [round(e.liq_after) for e in events] == [4800, 5100, 5160]


def test_a_completed_curve_with_no_reported_destination_moves_to_the_first_pool_seen_after_it():
    rows = [trade(1, 1, "buy", 85.0), trade(2, 30, "sell", 5.0, pool="Unreported", dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=None)
    assert info["destination_inferred"] and info["final_units"] == {CURVE: 0.0, "Unreported": 80.0}
    assert [round(e.liq_after) for e in events] == [5100, 4800]
    # with no other pool at all the units stay where they are: nothing vanishes
    events, info = build_events(flows(rows[:1]), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=None)
    assert not info["migrated"] and events[-1].liq_after == 5100.0


def test_a_withdrawal_shows_as_a_liquidity_event_and_classifies_as_pulled():
    rows = [trade(1, 1, "buy", 85.0)] + [trade(10 + i, 60 * i, "buy" if i % 2 else "sell", 0.2, pool=AMM, dex="pumpswap") for i in range(1, 60)]
    events, info = build_events(flows(rows, [lp(2, 60 * 60, "remove", 84.5)]), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert events[-1].kind == LP_REMOVE and events[-1].liq_after < 100
    o = classify(T0, events, T0 + 10 * 86400, Params())
    assert o.ended and o.cause == "liquidity_pulled" and o.duration_s == pytest.approx(3600 * 60)


def test_a_pool_that_pays_out_more_than_its_rows_brought_in_held_the_difference_from_its_first_row():
    # A pool opened with a deposit that has no row: 10 bought in, 60 withdrawn, so 50 were there from the start.
    rows = [trade(1, 5, "buy", 10.0, pool="Seeded", dex="pumpswap")]
    events, info = build_events(flows(rows, [lp(1, 9, "remove", 60.0)], pool="Seeded"), curve_pool=CURVE)
    assert [e.kind for e in events] == [LP_ADD, SWAP, LP_REMOVE]
    assert [round(e.liq_after) for e in events] == [3000, 3600, 0]
    assert info["openings"] == [{"pool": "Seeded", "units": 50.0, "usd": 3000.0, "dated_at": T0 + 300}]
    assert info["unseen_inflow_usd"] == pytest.approx(3000.0) and info["lp_unobservable_pools"] == []
    # the same on a DEX with no liquidity rows at all: a lone sell out of a pool never seen to receive anything
    events, info = build_events(flows([trade(1, 5, "sell", 3.0, pool="ThirdPartyPool", dex="raydium")]), curve_pool=CURVE)
    assert [round(e.liq_after) for e in events] == [180, 0] and info["unseen_inflow_usd"] == pytest.approx(180.0)
    assert info["lp_unobservable_pools"] == ["ThirdPartyPool"]


def test_the_destination_pool_can_be_short_of_more_than_the_curve_carried():
    # the curve's rows show 5 units, yet the new pool pays out 15: 10 more were there when it opened
    rows = [trade(1, 1, "buy", 5.0), trade(2, 30, "sell", 15.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM)
    assert [round(e.liq_after) for e in events] == [300, 900, 0]
    assert info["carried_units"] == 5.0 and info["openings"][0]["units"] == pytest.approx(10.0)


def test_a_reported_balance_above_what_the_rows_explain_was_there_from_the_first_row():
    rows = [trade(1, 5, "buy", 10.0, pool="Seeded", dex="pumpswap"), trade(2, 6, "sell", 2.0, pool="Seeded", dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, end_balances={"Seeded": 58.0})
    assert [round(e.liq_after) for e in events] == [3000, 3600, 3480]
    assert info["reconciled"] == [{"pool": "Seeded", "usd": pytest.approx(3000.0), "dated_at": T0 + 300, "kind": "unseen_deposit"}]
    # the gap is what the rows alone were short of, before the adjustment
    assert info["reported_liquidity_usd"] == pytest.approx(3480.0) and info["gap_to_reported_usd"] == pytest.approx(3000.0)
    # a curve still in use is squared the same way: buys with no rows
    events, info = build_events(flows([trade(1, 1, "buy", 10.0)]), curve_pool=CURVE, end_balances={CURVE: 60.0})
    assert [e.liq_after for e in events] == [3000.0, 3600.0] and info["reconciled"][0]["kind"] == "unseen_deposit"
    # a curve that has moved on is empty by then: nothing to square it with
    rows = [trade(1, 1, "buy", 85.0), trade(2, 30, "sell", 5.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM, end_balances={CURVE: 0.0, AMM: 80.0})
    assert info["reconciled"] == [] and events[-1].liq_after == 4800.0


def test_a_reported_balance_below_the_rows_is_an_unseen_withdrawal_only_where_withdrawals_have_no_rows():
    rows = [trade(1, 5, "buy", 100.0, pool="Ray", dex="raydium"), trade(2, 50, "buy", 1.0, pool="Ray", dex="raydium")]
    events, info = build_events(flows(rows), curve_pool=CURVE, end_balances={"Ray": 20.0})
    assert [round(e.liq_after) for e in events] == [6000, 1200]          # dated at the pool's last row, the latest it can be
    assert info["reconciled"][0]["kind"] == "unseen_withdrawal" and info["lp_unobservable_pools"] == ["Ray"]
    # under $100 the difference is left alone
    rows = [trade(1, 5, "buy", 100.0, pool=AMM, dex="pumpswap"), trade(2, 50, "buy", 1.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, end_balances={AMM: 100.0})
    assert events[-1].liq_after == 6060.0 and info["reconciled"] == [] and info["gap_to_reported_usd"] == pytest.approx(-60.0)


def test_fees_that_left_the_pool_are_taken_off_across_its_trades_in_proportion_to_the_amount_traded():
    # A curve whose trade rows include a 1% fee the curve does not keep: 300 units traded, 3 units of fees.
    rows = [trade(1, 1, "buy", 100.0), trade(2, 2, "sell", 50.0), trade(3, 3, "buy", 150.0)]
    events, info = build_events(flows(rows), curve_pool=CURVE, end_balances={CURVE: 197.0})
    assert [e.liq_after for e in events] == pytest.approx([99.0 * 60, 48.5 * 60, 197.0 * 60])
    assert info["fee_share"] == {CURVE: pytest.approx(0.01)}
    assert info["reconciled"] == [{"pool": CURVE, "usd": pytest.approx(-180.0), "share_of_volume": pytest.approx(0.01), "kind": "fees"}]
    assert info["gap_to_reported_usd"] == pytest.approx(-180.0)          # what the rows alone were off by
    # the same rows judged alone
    events, info = build_events(flows(rows), curve_pool=CURVE, end_balances={CURVE: 197.0}, adjust=False)
    assert events[-1].liq_after == 200.0 * 60 and info["reconciled"] == [] and info["gap_to_reported_usd"] == pytest.approx(-180.0)
    # the same on a PumpSwap pool the curve moved to: what the curve carried is not touched
    rows = [trade(1, 1, "buy", 85.0), trade(2, 30, "buy", 100.0, pool=AMM, dex="pumpswap"), trade(3, 31, "sell", 100.0, pool=AMM, dex="pumpswap")]
    events, info = build_events(flows(rows), curve_pool=CURVE, completed_at=T0 + 600, destination_pool=AMM, end_balances={AMM: 81.0, CURVE: 0.0})
    assert [e.liq_after for e in events] == pytest.approx([85.0 * 60, 183.0 * 60, 81.0 * 60])
    assert info["fee_share"] == {AMM: pytest.approx(0.02)}


def test_fees_and_an_opening_deposit_with_no_row_are_found_together():
    # Opened with 50 units that have no row; trades carry a 2% fee; the owner withdraws 40; 10.6 units are left.
    rows = [trade(1, 5, "buy", 20.0, pool="Seeded", dex="pumpswap"), trade(2, 6, "sell", 10.0, pool="Seeded", dex="pumpswap")]
    events, info = build_events(flows(rows, [lp(1, 9, "remove", 40.0)], pool="Seeded"), curve_pool=CURVE, end_balances={"Seeded": 19.4})
    # 50 + 20 - 0.4 = 69.6; - 10 - 0.2 = 59.4; - 40 = 19.4
    assert [e.liq_after for e in events] == pytest.approx([50.0 * 60, 69.6 * 60, 59.4 * 60, 19.4 * 60], abs=100.0)
    assert events[-1].liq_after == pytest.approx(19.4 * 60, abs=100.0)


def test_a_pool_with_liquidity_rows_is_observable_even_when_its_first_row_names_no_dex():
    events, info = build_events(flows([trade(1, 30, "buy", 1.0, pool=AMM, dex="meteora-damm-v2")], [lp(1, 10, "add", 9.0)]), curve_pool=CURVE)
    assert info["lp_unobservable_pools"] == [] and info["pools"][AMM]["dex"] == "meteora-damm-v2"
    # a pool with no balance reported is listed, not guessed at
    events, info = build_events(flows([trade(1, 30, "buy", 1.0, pool=AMM, dex="pumpswap")]), curve_pool=CURVE, end_balances={})
    assert info["pools_without_reported_balance"] == [AMM] and info["reported_liquidity_usd"] == 0.0


def test_gap_to_reported_balances_is_measured():
    events, info = build_events(flows([trade(1, 1, "buy", 10.0)]), curve_pool=CURVE, end_balances={CURVE: 12.0})
    assert info["gap_to_reported_usd"] == pytest.approx(120.0)


def test_rows_fetched_twice_count_once_and_order_is_stable():
    a, b = trade(1, 1, "buy", 1.0), trade(2, 1, "buy", 2.0)
    once = dedupe(flows([a, b]))
    assert dedupe(flows([b, a, a, b])) == once and len(once) == 2
