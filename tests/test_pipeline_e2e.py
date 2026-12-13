"""The whole path on a synthetic universe: HTTP -> raw store -> token table -> published numbers."""

import json

import httpx
import numpy as np
import pandas as pd
import pytest

from fake_api import ANY_AGE, NOW, PADS, SOL, FakeCoinGecko, make_universe
from longtail import analysis, pipeline
from longtail.cg import CoinGecko
from longtail.lifecycle import UNOBSERVED, Params, classify
from longtail.simulate import DAY, W
import pyarrow.parquet as pq

from longtail.store import RawStore, iter_parts

QUOTES = {SOL: "SOL"}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    universe = make_universe(700)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)
    out = pipeline.pull(cg, plan, tmp / "raw", tmp / "work", round_tag="r1", workers=4, clock=lambda: NOW, log=lambda *_: None)
    store.close()
    plan.snapshot = out["pulled_to"]
    tokens, diag = pipeline.build(tmp / "raw", plan, QUOTES, tmp / "work")
    return {"tmp": tmp, "universe": universe, "api": api, "plan": plan, "tokens": tokens, "diag": diag, "cg": cg, "store": store}


def test_every_launch_in_the_window_is_listed_and_none_is_lost(run):
    expected = {m for m, t in run["universe"].items() if NOW - 45 * DAY <= t["t0"] < NOW - 3600}
    assert run["diag"]["cohort_tokens"] == len(expected) == run["diag"]["sampled_tokens"]
    assert run["diag"]["excluded"] == {}
    assert set(run["diag"]["tokens"]["token"]) == expected


def test_each_token_gets_the_outcome_planted_in_its_history(run):
    head = run["tokens"][(run["tokens"].floor_usd == 5000) & (run["tokens"].silence_h == 24) & ~run["tokens"].anomalous_included].set_index("token")
    checked = hidden = 0
    for mint, row in head.iterrows():
        t = run["universe"][mint]
        truth = classify(0.0, t["events"], t["followup"] + W, Params(), lp_observable=t["observable"])
        if t["cause"] == UNOBSERVED and t["t_end"] < t["followup"] + W:
            # A withdrawal with no row: found from the reported balance, dated at the pool's last trade.
            hidden += 1
            if truth.ended:
                assert row["ended"] and row["cause"] == UNOBSERVED
                assert row["duration_days"] * DAY >= truth.duration_s - 1
            continue
        checked += 1
        assert row["ended"] == truth.ended, mint
        assert row["cause"] == truth.cause, mint
        assert row["duration_days"] * DAY == pytest.approx(truth.duration_s, abs=1.0), mint
    assert checked > 1200 and hidden > 5


def test_opening_deposits_with_no_row_and_pools_the_status_leaves_out_are_recovered(run):
    d = run["diag"]["tokens"].set_index("token")
    u = run["universe"]
    # a pool opened by a deposit that has no row: the rows and the reported balance give it back in full
    seeded = [m for m, t in u.items() if m in d.index and t["events"] and t["events"][0].kind == 1 and not any(r["attributes"]["kind"] == "add" for r in t["lps"][:1]) and t["observable"]]
    assert len(seeded) > 8
    for m in seeded:        # to within the $100 below which a gap to the reported balance is left alone
        assert d.loc[m, "unseen_inflow_usd"] == pytest.approx(u[m]["events"][0].dq_usd, abs=100.0), m
        assert d.loc[m, "final_liquidity_usd"] == pytest.approx(u[m]["events"][-1].liq_after, abs=100.0), m
    # a pool the status did not list is asked for by address, and its balance is then known
    left_out = [m for m, t in u.items() if m in d.index and t["status_lists_launch_pool_only"] and t["trades"]]
    assert len(left_out) > 50
    asked = [c for c in run["api"].calls if "/pools/multi/" in c]
    assert len(asked) == len(left_out)
    assert (d.loc[left_out, "pools_without_reported_balance"] == 0).all()
    for m in left_out:
        assert d.loc[m, "reported_liquidity_usd"] == pytest.approx(u[m]["final_units"] * 50.0, abs=0.01), m


def test_published_numbers_recover_the_planted_survival(run):
    res = analysis.analyse(run["tokens"], {"snapshot_utc": NOW}, n_boot=100)
    head = res["cells"][res["headline_cell"]]["launchpads"]
    for pad, truth in PADS:
        s = head[pad]["survival"]["7"]
        assert s["ci_low"] - 0.02 <= truth.survival(7) <= s["ci_high"] + 0.02
    assert res["cells"][res["headline_cell"]]["ordering_7d"] == ["meteora-dbc", "pump-fun"]
    # With 700 tokens every one on the weaker launchpad ended before 30 days, and some were launched long enough
    # before the cut-off to have been followed that far: read as zero, with an exact bound that holds the truth.
    s30 = head["pump-fun"]["survival"]["30"]
    assert s30["observable"] and s30["every_token_ended_before"] and s30["survival"] == 0.0
    truth_30 = PADS[0][1].survival(30)
    assert 0.0 < truth_30 <= s30["ci_high"] == s30["bootstrap"]["ci_high"]


def test_rebuilding_from_the_raw_store_gives_identical_numbers(run):
    again, _ = pipeline.build(run["tmp"] / "raw", run["plan"], QUOTES, run["tmp"] / "work2")
    a = analysis.analyse(run["tokens"], {}, n_boot=50)
    b = analysis.analyse(again, {}, n_boot=50)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_every_token_row_points_at_the_stored_responses_it_came_from(run):
    from longtail.store import read_rows

    stored = set(read_rows(run["tmp"] / "raw", columns=["call_id"]).column("call_id").to_pylist())
    d = run["diag"]["tokens"]
    assert all(set(calls) <= stored and len(calls) >= 2 for calls in d["calls"])
    assert (d["gap_to_reported_usd"].abs() < 1.0).mean() > 0.9      # rows reconcile with reported balances


def test_a_second_pull_in_the_same_round_makes_no_calls(run):
    before = len(run["api"].calls)
    pipeline.pull(run["cg"], run["plan"], run["tmp"] / "raw", run["tmp"] / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None)
    assert len(run["api"].calls) == before


def test_a_pull_stopped_before_its_responses_reach_disk_asks_for_them_again(tmp_path):
    """The power cut of 12 Dec 2026. Tokens had been marked as pulled while their responses were
    still in memory, so the next run would have skipped them and left a hole in their histories."""
    universe = make_universe(30, seed=4)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)
    api = FakeCoinGecko(universe)
    raw, work = tmp_path / "raw", tmp_path / "work"
    quiet = dict(clock=lambda: NOW, log=lambda *_: None)

    def client(store):
        return CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)

    store = RawStore(raw, flush_rows=10**9, flush_seconds=1e9)
    pipeline.pull(client(store), plan, raw, work, round_tag="r1", workers=2, stages=("lists",), **quiet)
    store.flush = lambda: []                  # from here on nothing reaches the disk: the machine is about to lose power
    pipeline.pull(client(store), plan, raw, work, round_tag="r1", workers=2, **quiet)
    marked = [json.loads(line)["task"] for line in (work / "progress.jsonl").read_text().splitlines()]
    assert [t for t in marked if t.startswith("history")] == []

    # the next run, on a fresh process, asks again and every token gets its outcome
    store = RawStore(raw, flush_rows=400)
    out = pipeline.pull(client(store), plan, raw, work, round_tag="r1", workers=2, **quiet)
    store.close()
    plan.snapshot = out["pulled_to"]
    tokens, diag = pipeline.build(raw, plan, QUOTES, work)
    assert diag["excluded"] == {}
    assert set(tokens["token"]) == {m for m, t in universe.items() if t["t0"] < NOW - 3600.0}


def test_launches_listed_in_a_round_are_pulled_in_that_round(tmp_path):
    """Found on 13 Dec 2026: a round drew its sample from the lists as they stood when the round
    before it ended, so launches listed during a round were pulled one round late, and the build
    in between left them out as "no status row" (5,777 of 31,547 sampled tokens on 11 Dec)."""
    import time

    universe = make_universe(60, seed=6)
    api = FakeCoinGecko(universe)
    raw, work = tmp_path / "raw", tmp_path / "work"
    quiet = dict(clock=lambda: NOW, log=lambda *_: None)
    store = RawStore(raw, flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    pads = [p for p, _ in PADS]

    first = pipeline.Plan(launchpads=pads, windows=[[NOW - 45 * DAY, NOW - 20 * DAY]], **ANY_AGE)
    out = pipeline.pull(cg, first, raw, work, round_tag="r1", workers=2, **quiet)
    store.flush()
    frozen = dict(snapshot=out["pulled_to"], raw_until=time.time())      # what `longtail pull` writes into the plan after a round

    # the next round: the launch window has moved on, and the plan still carries the first round's frozen time
    second = pipeline.Plan(launchpads=pads, windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE, **frozen)
    out = pipeline.pull(cg, second, raw, work, round_tag="r2", workers=2, **quiet)
    store.close()
    second.snapshot, second.raw_until = out["pulled_to"], time.time()
    tokens, diag = pipeline.build(raw, second, QUOTES, work)
    assert diag["excluded"] == {}
    assert set(tokens["token"]) == {m for m, t in universe.items() if t["t0"] < NOW - 3600.0}


def _table(tmp, universe, handle=None, page_cap=40, **plan_extra):
    """Pull and build one pump.fun universe; returns the token table and the build's bookkeeping."""
    api = FakeCoinGecko(universe, page_cap=page_cap)
    transport = httpx.MockTransport((lambda request: handle(api, request)) if handle else api.handle)
    store = RawStore(tmp / "raw")
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=transport), sleep=lambda s: None)
    plan = pipeline.Plan(launchpads=["pump-fun"], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE, **plan_extra)
    out = pipeline.pull(cg, plan, tmp / "raw", tmp / "work", round_tag="r1", workers=1, clock=lambda: NOW, log=lambda *_: None)
    store.close()
    plan.snapshot = out["pulled_to"]
    tokens, diag = pipeline.build(tmp / "raw", plan, QUOTES, tmp / "work")
    return tokens.sort_values(list(tokens.columns[:2])).reset_index(drop=True), diag


def test_a_token_with_more_trades_than_one_request_can_page_is_pulled_in_full(tmp_path, monkeypatch):
    """Found on 13 Dec 2026: a token with more trades in one request than its page limit was left
    out as "trade pages cut off". Those are the busiest tokens, the ones most likely to be alive.
    Rows come newest first, so the pages in hand reach down to the oldest row received, and the
    rest of the request can be asked for as a request of its own."""
    monkeypatch.setattr(pipeline, "TRADE_WINDOW_S", 400 * DAY)        # one span per token, so a busy token overflows its page limit
    universe = make_universe(40, seed=9)
    busy = [m for m, t in universe.items() if t["pad"] == "pump-fun" and len(t["trades"]) > 40 and t["t0"] < NOW - 3600]
    assert busy
    whole, _ = _table(tmp_path / "roomy", universe)                                   # 400 pages to a request: nothing overflows
    tight, diag = _table(tmp_path / "tight", universe, max_trade_pages=1)             # one page to a request: every busy token does
    assert diag["excluded"] == {}
    assert set(busy) <= set(tight["token"])
    pd.testing.assert_frame_equal(tight, whole)


def test_a_token_too_busy_to_pull_at_all_is_excluded_and_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "TRADE_WINDOW_S", 400 * DAY)
    universe = make_universe(40, seed=9)
    tokens, diag = _table(tmp_path, universe, max_trade_pages=1, max_token_pages=1)   # at most one page (40 trades) a token
    huge = [m for m, t in universe.items() if t["pad"] == "pump-fun" and len(t["trades"]) > 40 and t["t0"] < NOW - 3600]
    assert huge and diag["excluded"] == {"trade pages cut off": len(huge)}
    assert not set(huge) & set(tokens["token"])


def test_a_request_given_up_on_and_asked_again_in_smaller_spans_does_not_exclude_the_token(tmp_path):
    """Found on 13 Dec 2026: when the API timed out part way through a request, the pages already
    stored stayed in the store without an end, the span was halved and asked again in full, and
    the build then read the unfinished request as a history that had been cut off."""
    universe = make_universe(40, seed=9)

    def gives_up_on_page_two_of_a_wide_span(api, request):
        q = dict(request.url.params)
        if request.url.path.endswith("/trades/range") and "cursor" in q and int(q["to"]) - int(q["from"]) > 3 * DAY:
            return httpx.Response(408, json={"status": {"error_code": 408, "error_message": "Request timed out"}})
        return api.handle(request)

    whole, _ = _table(tmp_path / "steady", universe, page_cap=5)
    patchy, diag = _table(tmp_path / "patchy", universe, page_cap=5, handle=gives_up_on_page_two_of_a_wide_span)
    opened = [json.loads(m)["page"] for m in pq.read_table(next(iter_parts(tmp_path / "patchy" / "raw", kind="token_trades_range")), columns=["meta"]).column("meta").to_pylist()]
    assert opened                                              # the scenario did happen: there are stored trade pages
    assert diag["excluded"] == {}
    pd.testing.assert_frame_equal(patchy, whole)


def test_trade_rows_stored_by_something_other_than_a_pull_do_not_enter_the_build(tmp_path):
    """Found on 13 Dec 2026: probe calls of 10 Dec stored trade rows for tokens that were not in the
    sample then. Once such a token was sampled, the build read the probe's rows, which carry no time
    span, and stopped. Only what a pull stored is evidence of what a pull covered."""
    universe = make_universe(40, seed=9)
    whole, _ = _table(tmp_path / "plain", universe)

    api = FakeCoinGecko(universe)
    store = RawStore(tmp_path / "probed" / "raw")
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    token = sorted(m for m, t in universe.items() if t["pad"] == "pump-fun" and t["trades"] and t["t0"] < NOW - 3600)[0]
    cg.get(f"/onchain/networks/solana/tokens/{token}/trades/range", {"from": int(NOW - 40 * DAY), "to": int(NOW), "per_page": 5},
           kind="token_trades_range", meta={"probe": "not_listed_fresh_1h", "token": token, "attempt": 0})
    plan = pipeline.Plan(launchpads=["pump-fun"], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)
    out = pipeline.pull(cg, plan, tmp_path / "probed" / "raw", tmp_path / "probed" / "work", round_tag="r1", workers=1, clock=lambda: NOW, log=lambda *_: None)
    store.close()
    plan.snapshot = out["pulled_to"]
    tokens, diag = pipeline.build(tmp_path / "probed" / "raw", plan, QUOTES, tmp_path / "probed" / "work")
    assert diag["excluded"] == {}
    pd.testing.assert_frame_equal(tokens.sort_values(list(tokens.columns[:2])).reset_index(drop=True), whole)


def test_sample_is_reproducible_and_weighted_by_stratum():
    cohort = pd.DataFrame({
        "token": [f"t{i:03d}" for i in range(300)],
        "launchpad": ["pump-fun"] * 250 + ["meteora-dbc"] * 50,
        "t0": [NOW - (i % 5) * DAY for i in range(300)],
        "pool": "p", "quote": SOL, "listed_by_call": "c",
    })
    s1 = pipeline.draw_sample(cohort, {"pump-fun": 10, "meteora-dbc": None}, seed=1)
    s2 = pipeline.draw_sample(cohort.sample(frac=1.0, random_state=2), {"pump-fun": 10, "meteora-dbc": None}, seed=1)
    assert s1["token"].tolist() == s2["token"].tolist()
    assert (s1.launchpad == "pump-fun").sum() == 50 and (s1.launchpad == "meteora-dbc").sum() == 50
    assert set(s1[s1.launchpad == "pump-fun"].weight) == {5.0} and set(s1[s1.launchpad == "meteora-dbc"].weight) == {1.0}
    assert s1.weight.sum() == 300
    assert pipeline.draw_sample(cohort, {"pump-fun": 10}, seed=2)["token"].tolist() != s1["token"].tolist()


def test_headline_is_recomputed_with_the_first_listed_quote_assets_when_the_list_has_grown(run, tmp_path):
    from longtail import report

    other = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    plan_path = tmp_path / "plan.json"
    run["plan"].save(plan_path)
    # the list in force counts SOL; the list "first committed" here does not, so every token loses its liquidity
    grown = tmp_path / "grown.json"
    grown.write_text(json.dumps({"solana": {SOL: "SOL", other: "USDC"}, "solana_committed": [other]}))
    result, tokens, _ = report.build_results(run["tmp"] / "raw", plan_path, tmp_path / "work", quotes_path=grown, manifest_path=tmp_path / "none.json", n_boot=20)
    v, meta = result["variants"]["committed_quote_list"], result["variants"]["committed_quote_list_meta"]
    head = result["cells"][result["headline_cell"]]["launchpads"]
    assert set(v) == set(head) and all(v[p]["n"] == head[p]["n"] for p in head)
    # nothing counts as real liquidity: every token ends at launch, so no group is followed to day 7
    assert all(x["7"] in (None, 0.0) for x in v.values())
    assert any(b["survival"]["7"]["survival"] > 0 for b in head.values())
    assert meta["quote_assets"] == ["USDC"] and 0 < meta["tokens_with_a_different_outcome"] <= meta["tokens_compared"] == result["meta"]["tokens"]

    # an unchanged list publishes no variant
    same = tmp_path / "same.json"
    same.write_text(json.dumps({"solana": {SOL: "SOL"}, "solana_committed": [SOL]}))
    result2, _, _ = report.build_results(run["tmp"] / "raw", plan_path, tmp_path / "work2", quotes_path=same, manifest_path=tmp_path / "none.json", n_boot=20)
    assert "committed_quote_list" not in result2["variants"] and "rows_only" in result2["variants"]


def test_launch_lists_are_recorded_slice_by_slice_and_not_fetched_twice(tmp_path):
    universe = make_universe(300)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp_path / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    pads = [p for p, _ in PADS]
    start, end = NOW - 6 * DAY, NOW - 1 * DAY
    first = pipeline.list_launches(cg, pads, start, end, tmp_path / "work", workers=4, clock=lambda: NOW, log=lambda *_: None)
    calls = len(api.calls) if hasattr(api, "calls") else None
    again = pipeline.list_launches(cg, pads, start, end, tmp_path / "work", workers=4, clock=lambda: NOW, log=lambda *_: None)
    assert first["slices"] > 3 * 5                                                # default slices: minutes for pump.fun, hours for the rest
    # the same stretch asked for with another slice length is still not fetched again
    wider = pipeline.list_launches(cg, pads, start, end, tmp_path / "work", workers=4, clock=lambda: NOW, log=lambda *_: None, slice_s={"pump-fun": 600.0})
    assert wider["slices"] == 0
    store.close()
    assert first["slices"] > 0 and first["failed"] == 0 and first["too_old"] == 0
    assert again["slices"] == 0 and again["pages"] == 0                       # nothing is listed twice
    if calls is not None:
        assert len(api.calls) == calls
    # every launch inside whole slices of the window is in the cohort rebuilt from the stored rows
    plan = pipeline.Plan(launchpads=pads, windows=[[start, end]], **ANY_AGE)
    plan.snapshot = NOW
    cohort = pipeline.parse_cohort(tmp_path / "raw", plan)
    expected = {m for m, t in universe.items() if start <= t["t0"] < end}
    assert set(cohort["token"]) == expected
    # a list recorded too late to be relied on covers nothing
    strict = pipeline.Plan(launchpads=pads, windows=[[start, end]], list_min_age_s=-1e12, list_max_age_s=-1e11)
    strict.snapshot = NOW
    assert pipeline.parse_cohort(tmp_path / "raw", strict).empty


def test_trades_are_asked_for_in_week_long_spans_and_a_span_that_times_out_is_halved(tmp_path):
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        lo, hi = int(q["from"]), int(q["to"])
        asked.append((lo, hi))
        if hi - lo > 3 * DAY:                                       # this server gives up on anything over three days
            return httpx.Response(408, json={"status": {"error_code": 408, "error_message": "Request timed out"}})
        return httpx.Response(200, json={"data": [], "meta": {}})

    store = RawStore(tmp_path / "raw")
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
    res = pipeline.fetch_trades(cg, "mint", NOW - 20 * DAY, NOW - 1 * DAY)
    store.close()
    assert res["complete"]
    served = sorted(x for x in asked if x[1] - x[0] <= 3 * DAY)
    assert served[0][0] == int(NOW - 20 * DAY) and served[-1][1] == int(NOW - 1 * DAY)
    assert all(a[1] == b[0] for a, b in zip(served, served[1:]))        # no hole between the spans that were answered
    assert max(hi - lo for lo, hi in asked) == 7 * DAY


def test_trades_stop_an_hour_after_the_reported_last_trade():
    t0, now = NOW - 30 * DAY, NOW
    assert pipeline.trades_end(t0, now, None) == t0 + 7 * DAY          # never traded: the first week confirms it
    assert pipeline.trades_end(t0, now, t0 + 120) == t0 + 120 + 3600
    assert pipeline.trades_end(t0, now, now - 10) == now


def test_a_full_round_asks_for_every_token_up_to_the_data_time_and_the_build_then_requires_it(tmp_path):
    universe = make_universe(60, seed=3)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)

    def spans(full: bool, where) -> tuple[dict, dict]:
        api = FakeCoinGecko(universe)
        store = RawStore(where / "raw", flush_rows=400)
        cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
        out = pipeline.pull(cg, plan, where / "raw", where / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None, full=full)
        store.close()
        reach = {}
        for line in (where / "work" / "progress.jsonl").read_text().splitlines():
            d = json.loads(line)
            if d["task"].startswith("history_latest|"):
                reach[d["task"].split("|")[1]] = d["to"]
        return reach, out

    cut, _ = spans(False, tmp_path / "cut")
    full, out = spans(True, tmp_path / "full")
    assert min(full.values()) >= out["pulled_to"]                       # every token reaches the data time
    assert sum(1 for v in cut.values() if v < out["pulled_to"]) > 20   # without it, quiet tokens stop at their last trade
    plan.snapshot, plan.full_history = out["pulled_to"], True
    _, diag = pipeline.build(tmp_path / "full" / "raw", plan, QUOTES, tmp_path / "full" / "work")
    assert diag["excluded"] == {}
    # the same requirement on the histories that were cut short leaves those tokens out, by name of the reason
    _, short = pipeline.build(tmp_path / "cut" / "raw", plan, QUOTES, tmp_path / "cut" / "work")
    assert set(short["excluded"]) == {"trade history does not reach the snapshot"} and short["excluded"]["trade history does not reach the snapshot"] > 20


def test_the_final_round_pulls_in_full_the_tokens_it_names_and_those_with_no_finished_pull(tmp_path):
    """Amendment 11: the final round cannot pull every token to its data time. It pulls in full the
    tokens named to it and those with no finished pull; the rest stop an hour after their last trade."""
    universe = make_universe(60, seed=3)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)

    def round_(where, tag, **how) -> tuple[dict, float]:
        api = FakeCoinGecko(universe)
        store = RawStore(where / "raw", flush_rows=400)
        cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
        out = pipeline.pull(cg, plan, where / "raw", where / "work", round_tag=tag, workers=2, clock=lambda: NOW, log=lambda *_: None, **how)
        store.close()
        reach = {}
        for line in (where / "work" / "progress.jsonl").read_text().splitlines():
            d = json.loads(line)
            if d["task"].startswith("history_latest|"):
                reach[d["task"].split("|")[1]] = d["to"]
        return reach, out["pulled_to"]

    first, t_to = round_(tmp_path / "a", "r1")
    quiet = sorted(t for t, to in first.items() if to < t_to)
    assert len(quiet) > 20
    named = set(quiet[:5])
    second, t_to = round_(tmp_path / "a", "r2", full_tokens=named, full_unpulled=True)
    assert all(second[t] >= t_to for t in named)                         # the named tokens reach the data time
    assert all(second[t] < t_to for t in quiet[5:])                      # the others, pulled before, are still cut short
    fresh, t_to = round_(tmp_path / "b", "r1", full_unpulled=True)
    assert min(fresh.values()) >= t_to                                   # a token with no finished pull is pulled in full


def test_a_round_that_runs_out_of_credits_ends_with_what_it_has_and_the_build_counts_the_rest(tmp_path):
    """The final round is the last one there are credits for. If they run out part way, what was
    pulled is kept and judged, and every token not reached is left out and counted by its reason."""
    from longtail.cg import Budget

    universe = make_universe(60, seed=3)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)

    def round_(where, cap: int) -> dict:
        api = FakeCoinGecko(universe)
        store = RawStore(where / "raw", flush_rows=400)
        cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, budget=Budget(where / "budget.json", cap=cap), client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
        out = pipeline.pull(cg, plan, where / "raw", where / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None)
        store.close()
        return out

    whole = round_(tmp_path / "whole", 10**9)
    assert whole["stopped"] is None
    spent = json.loads((tmp_path / "whole" / "budget.json").read_text())["credits"]
    short = round_(tmp_path / "short", int(spent * 0.7))
    assert short["stopped"] == "credits" and short["pulled_to"] == whole["pulled_to"]
    plan.snapshot = short["pulled_to"]
    tokens, diag = pipeline.build(tmp_path / "short" / "raw", plan, QUOTES, tmp_path / "short" / "work")
    left_out = sum(diag["excluded"].values())
    assert 0 < left_out < diag["sampled_tokens"] and diag["analysed_tokens"] == diag["sampled_tokens"] - left_out
    assert set(diag["excluded"]) <= {"trade history was not pulled", "trade history does not reach the last reported trade", "trade history does not reach the snapshot",
                                     "pull stopped part way"}
    pulled = {json.loads(line)["task"].split("|")[1] for line in (tmp_path / "short" / "work" / "progress.jsonl").read_text().splitlines() if line.startswith('{"') and '"history|' in line}
    assert set(diag["tokens"]["token"]) <= pulled                       # no token is judged that was not pulled


def test_the_stream_shows_what_share_of_launches_the_pool_list_carries(tmp_path):
    from datetime import datetime, timezone

    from longtail import report

    universe = make_universe(60, seed=4)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp_path / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], **ANY_AGE)

    def frame(at: float, body: dict) -> None:
        store.append(source="coingecko-ws", kind="onchain_new_token", method="WS", url="wss://x", params={}, status=200,
                     body=json.dumps(body).encode(), fetched_at=datetime.fromtimestamp(at, timezone.utc))

    # The stream is connected for the first 20 days of the window, then drops for a day, then is back.
    start, stop, back = NOW - 45 * DAY, NOW - 25 * DAY, NOW - 24 * DAY
    for at in list(np.arange(start, stop, 10.0)) + list(np.arange(back, NOW - 2 * DAY, 10.0)):
        frame(float(at), {"type": "ping", "message": int(at)})
    traded = sorted(universe.values(), key=lambda t: t["t0"])
    announced = []
    for t in traded:
        frame(t["t0"] + 5, {"ty": "launchpad_new", "ta": t["mint"], "pa": t["curve"], "t": int(t["t0"]), "n": "solana"})
        announced.append(t)
    # launches that never traded: the pool list will never carry them
    ghosts = {}
    for i, t in enumerate(traded[:40]):
        mint, curve = f"Ghost{i:03d}", f"Ghost{i:03d}Curve"
        api.unlisted[curve] = ({**t, "mint": mint, "curve": curve, "pool": curve, "final_units": 0.0}, t["pad"])
        ghosts[mint] = t["pad"]
        frame(t["t0"] + 7, {"ty": "launchpad_new", "ta": mint, "pa": curve, "t": int(t["t0"]) + 1, "n": "solana"})
    store.flush()
    pipeline.pull(cg, plan, tmp_path / "raw", tmp_path / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None, stages=("lists",))
    store.close()
    asked = [c for c in api.calls if "/pools/multi/" in c]
    assert asked and len(asked) == -(-(len(announced) + len(ghosts)) // pipeline.POOLS_PER_CALL)
    launches, stretches = pipeline.stream_table(tmp_path / "raw", plan)
    assert len(launches) == len(announced) + len(ghosts) and launches["launchpad"].notna().all()
    connected = launches[launches["connected"]]
    assert 0 < len(connected) < len(launches)                 # the day the stream was down is not counted
    assert not connected["t"].between(stop, back).any()
    summ = report.stream_summary(launches, stretches)
    for pad, x in summ["by_launchpad"].items():
        g = connected[(connected["launchpad"] == pad) & connected["listing_recorded"]]
        ghosts_here = g["token"].str.startswith("Ghost").sum()
        assert x["announced"] == len(g) and x["in_pool_list"] == len(g) - ghosts_here     # only the ghosts are missing
        if "share_traded" in x:
            assert x["share_traded"] == pytest.approx((len(g) - ghosts_here) / len(g))
    # a pool the API did not know yet is asked again next time, and only that one
    late = "LateCurve"
    store = RawStore(tmp_path / "raw", flush_rows=400)
    frame(NOW - 3 * DAY, {"ty": "launchpad_new", "ta": "Late", "pa": late, "t": int(NOW - 3 * DAY), "n": "solana"})
    store.flush(); store.close()
    for known in (False, True):
        store = RawStore(tmp_path / "raw", flush_rows=400)
        cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
        if known:
            api.unlisted[late] = ({**traded[0], "mint": "Late", "curve": late, "pool": late, "final_units": 0.0}, traded[0]["pad"])
        n = len(api.calls)
        pipeline.fetch_stream_dexes(cg, tmp_path / "raw")
        store.close()
        assert [c for c in api.calls[n:] if "/pools/multi/" in c] == [f"/onchain/networks/solana/pools/multi/{late}"]
    # once answered it is not asked for again
    n = len(api.calls)
    store = RawStore(tmp_path / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    pipeline.fetch_stream_dexes(cg, tmp_path / "raw")
    store.close()
    assert len([c for c in api.calls[n:] if "/pools/multi/" in c]) == 0


def test_a_launch_announced_after_the_launch_window_is_neither_looked_up_nor_counted(tmp_path):
    from datetime import datetime, timezone

    universe = make_universe(20, seed=6)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp_path / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    window_end = NOW - 2 * DAY
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, window_end]], **ANY_AGE)

    def frame(at: float, body: dict) -> None:
        store.append(source="coingecko-ws", kind="onchain_new_token", method="WS", url="wss://x", params={}, status=200,
                     body=json.dumps(body).encode(), fetched_at=datetime.fromtimestamp(at, timezone.utc))

    for at in np.arange(NOW - 45 * DAY, NOW - 3600.0, 10.0):
        frame(float(at), {"type": "ping", "message": int(at)})
    inside = [t for t in universe.values() if t["t0"] < window_end - 600]
    for t in inside:
        frame(t["t0"] + 5, {"ty": "launchpad_new", "ta": t["mint"], "pa": t["curve"], "t": int(t["t0"]), "n": "solana"})
    # the stream goes on announcing after the window has closed: these launches are in no launch list and in no share
    after = {}
    for i in range(40):
        mint, curve = f"After{i:03d}", f"After{i:03d}Curve"
        api.unlisted[curve] = ({**inside[0], "mint": mint, "curve": curve, "pool": curve, "final_units": 0.0}, inside[0]["pad"])
        after[mint] = curve
        frame(window_end + 600 + 60 * i, {"ty": "launchpad_new", "ta": mint, "pa": curve, "t": int(window_end + 600 + 60 * i), "n": "solana"})
    store.flush()
    pipeline.pull(cg, plan, tmp_path / "raw", tmp_path / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None, stages=("lists",))
    store.close()
    asked = {p for c in api.calls if "/pools/multi/" in c for p in c.rsplit("/", 1)[1].split(",")}
    assert asked == {t["curve"] for t in inside}                      # no credit goes on a launch outside the window
    launches, stretches = pipeline.stream_table(tmp_path / "raw", plan)
    assert set(launches["token"]) == {t["mint"] for t in inside} and launches["launchpad"].notna().all()
    assert stretches["end"].max() <= window_end                       # nor are the hours after it counted as hours the stream covered
