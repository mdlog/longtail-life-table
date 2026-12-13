"""Hand-made token histories with known answers, one per rule in METHODS.md."""

import pytest

from longtail.lifecycle import (
    LP_ADD, LP_REMOVE, NEVER, PULLED, SILENT, SOLD, SWAP, UNOBSERVED,
    Event, Params, classify,
)

H = 3600.0
D = 86400.0
P = Params(floor_usd=5_000, silence_s=D)


def history(steps, start_level=0.0):
    """steps: (t, kind, dq_usd[, anomalous]) -> events with running liquidity."""
    level, out = start_level, []
    for step in steps:
        t, kind, dq = step[:3]
        level += dq
        out.append(Event(t, kind, dq, level, step[3] if len(step) > 3 else False))
    return out


def buy(t, usd, anomalous=False):
    return (t, SWAP, usd, anomalous)


def sell(t, usd, anomalous=False):
    return (t, SWAP, -usd, anomalous)


def test_token_that_never_reaches_the_floor_ends_at_launch():
    ev = history([buy(60, 800), buy(120, 900), sell(600, 1500)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.ended and o.cause == NEVER and o.duration_s == 0
    assert o.detail["peak_liquidity"] == 1700


def test_trading_stopped_is_dated_at_the_last_trade_not_at_the_end_of_the_silence():
    ev = history([buy(60, 6000), buy(2 * H, 500), sell(5 * H, 200)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.ended and o.cause == SILENT
    assert o.duration_s == 5 * H and o.end_time == 5 * H
    assert o.detail["liquidity_at_end"] == 6300      # the money was still there
    assert o.alive_intervals == [(60, 5 * H + D)]


def test_sold_down_when_sellers_take_the_money_out():
    ev = history([buy(60, 9000), sell(3 * H, 2500), sell(4 * H, 2500), sell(30 * H, 100)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.ended and o.cause == SOLD
    assert o.end_time == 4 * H                       # the sale that crossed the floor
    assert o.detail["net_sold_usd"] == 5000 and o.detail["lp_withdrawn_usd"] == 0


def test_liquidity_pulled_when_a_withdrawal_takes_it_below_the_floor():
    ev = history([
        (10, LP_ADD, 20_000), buy(60, 1000), sell(H, 500),
        (2 * H, LP_REMOVE, -19_000), sell(2 * H + 60, 1400),
    ])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.ended and o.cause == PULLED and o.end_time == 2 * H
    assert o.detail["lp_share"] > 0.9


def test_small_withdrawal_after_a_sell_off_is_still_sold_down():
    # Sellers take 14k, then the provider removes the last 2k: selling did the damage.
    ev = history([(10, LP_ADD, 20_000), sell(H, 14_000), (2 * H, LP_REMOVE, -2_000)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.cause == SOLD and o.end_time == 2 * H
    assert o.detail["swap_share"] == pytest.approx(14 / 16)


def test_unexplained_fall_on_a_dex_without_withdrawal_data_is_reported_as_unobserved():
    # Liquidity vanishes between two trades with no matching swap flow.
    ev = [
        Event(10, SWAP, 9000, 9000), Event(H, SWAP, 100, 9100),
        Event(2 * H, SWAP, -50, 300),                 # reserves collapsed, the swap explains 50
    ]
    o = classify(0, ev, snapshot=10 * D, params=P, lp_observable=False)
    assert o.cause == UNOBSERVED
    assert o.detail["swap_share"] < 0.01


def test_migration_between_pools_is_not_a_death():
    # Curve liquidity leaves and lands in the DEX pool a minute later; trading continues.
    ev = history([
        buy(60, 12_000),
        (H, LP_REMOVE, -12_000),          # taken out of the launchpad pool
        (H + 60, LP_ADD, 12_000),         # deposited in the DEX pool
        buy(H + 120, 300), buy(9 * D + 20 * H, 50),
    ])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert not o.ended                    # alive at the snapshot: censored
    assert o.duration_s == 9 * D          # at the cut-off C - W
    assert o.revived                      # the one-minute dip is counted as a drop-and-return


def test_token_alive_at_snapshot_is_censored_at_cutoff():
    ev = history([buy(60, 8000), buy(9 * D + 23 * H, 10)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert not o.ended and o.cause is None and o.duration_s == 9 * D


def test_end_after_the_cutoff_is_not_counted():
    # Falls below the floor two hours before the snapshot: inside the last W.
    ev = history([buy(60, 8000), buy(9 * D, 10), sell(10 * D - 2 * H, 7000)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert not o.ended and o.duration_s == 9 * D


def test_token_launched_after_the_cutoff_is_excluded():
    assert classify(9.5 * D, [], snapshot=10 * D, params=P) is None


def test_recovery_means_not_ended_and_the_last_spell_decides():
    ev = history([
        buy(60, 6000), sell(H, 3000),               # drops out
        buy(3 * D, 4000), sell(3 * D + H, 6500),    # comes back, then is sold down for good
    ])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.ended and o.cause == SOLD and o.end_time == 3 * D + H
    assert o.revived and len(o.alive_intervals) == 2
    assert o.alive_at(30 * 60) and not o.alive_at(2 * D) and o.alive_at(3 * D + 60)


def test_anomalous_trades_do_not_keep_a_token_alive_unless_included():
    ev = history([buy(60, 6000), buy(H, 100)] + [buy(H + k * 6 * H, 5, True) for k in range(1, 40)])
    strict = classify(0, ev, snapshot=10 * D, params=P)
    assert strict.ended and strict.cause == SILENT and strict.end_time == H
    loose = classify(0, ev, snapshot=10 * D, params=Params(5_000, D, include_anomalous=True))
    assert not loose.ended
    # Flagged trades still move reserves in both runs.
    assert strict.detail["liquidity_at_end"] == 6100
    # Flagged trades ran to within a day of the snapshot, so with them included the token is alive.


def test_floor_and_window_change_the_outcome_as_expected():
    ev = history([buy(60, 3000), buy(2 * D, 100), buy(4 * D + H, 100)])
    assert classify(0, ev, 20 * D, Params(5_000, D)).cause == NEVER
    low = classify(0, ev, 20 * D, Params(1_000, D))
    assert low.cause == SILENT and low.end_time == 4 * D + H and low.revived   # 2-day gaps > 24 h
    wide = classify(0, ev, 20 * D, Params(1_000, 7 * D))
    assert wide.cause == SILENT and wide.end_time == 4 * D + H and not wide.revived


def test_withdrawal_during_the_silence_window_is_a_liquidity_end():
    ev = history([(10, LP_ADD, 10_000), buy(H, 50), (10 * H, LP_REMOVE, -10_000)])
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.cause == PULLED and o.end_time == 10 * H


def test_quote_price_move_with_no_dominant_flow_uses_tie_break_and_flags_it():
    # Level falls 6k -> 4k with only 500 of selling and 600 withdrawn: neither is half.
    ev = [
        Event(10, LP_ADD, 6000, 6000), Event(H, LP_REMOVE, -600, 5400),
        Event(2 * H, SWAP, -500, 4000),
    ]
    o = classify(0, ev, snapshot=10 * D, params=P)
    assert o.cause == PULLED and o.detail["tie_break"]


def test_alive_at_the_snapshot_is_not_the_same_as_not_yet_ended():
    """A token that falls below the floor less than one window before the snapshot has not ended
    (no end is counted after C - W), but it is not alive at the snapshot either. The comparison with
    the obvious recipe is made at the snapshot, so the token row carries both."""
    from longtail.outcomes import outcome_rows

    snap = 20 * D
    held = history([(0.0, SWAP, 9_000.0)] + [(k * H, SWAP, 1.0) for k in range(1, 480)])                       # trades hourly to the snapshot
    fell = history([(0.0, SWAP, 9_000.0)] + [(k * H, SWAP, 1.0) for k in range(1, 470)] + [(snap - 6 * H, LP_REMOVE, -6_000.0), (snap - 5 * H, SWAP, 1.0)])
    quiet = history([(0.0, SWAP, 9_000.0)] + [(k * H, SWAP, 1.0) for k in range(1, 450)])                       # last trade 30 hours before
    rows = {name: [r for r in outcome_rows(name, "x", 0.0, ev, snap) if r["floor_usd"] == 5000 and r["silence_h"] == 24 and not r["anomalous_included"]][0]
            for name, ev in (("held", held), ("fell", fell), ("quiet", quiet))}
    assert not rows["held"]["ended"] and rows["held"]["alive_at_snapshot"]
    assert not rows["fell"]["ended"] and not rows["fell"]["alive_at_snapshot"]          # censored, yet not alive at C
    assert rows["quiet"]["ended"] and not rows["quiet"]["alive_at_snapshot"]            # silent for 31 h: its end, the last trade, is before C - W
