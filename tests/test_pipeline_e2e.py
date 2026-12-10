"""The whole path on a synthetic universe: HTTP -> raw store -> token table -> published numbers."""

import json

import httpx
import pandas as pd
import pytest

from fake_api import NOW, PADS, SOL, FakeCoinGecko, make_universe
from longtail import analysis, pipeline
from longtail.cg import CoinGecko
from longtail.lifecycle import UNOBSERVED, Params, classify
from longtail.simulate import DAY, W
from longtail.store import RawStore

QUOTES = {SOL: "SOL"}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    universe = make_universe(700)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]])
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


def test_published_numbers_recover_the_planted_survival(run):
    res = analysis.analyse(run["tokens"], {"snapshot_utc": NOW}, n_boot=100)
    head = res["cells"][res["headline_cell"]]["launchpads"]
    for pad, truth in PADS:
        s = head[pad]["survival"]["7"]
        assert s["ci_low"] - 0.02 <= truth.survival(7) <= s["ci_high"] + 0.02
    assert res["cells"][res["headline_cell"]]["ordering_7d"] == ["meteora-dbc", "pump-fun"]
    # With 700 tokens nobody on the weaker launchpad was followed past 30 days: reported as such, not extrapolated.
    assert head["pump-fun"]["survival"]["30"] == {"observable": False}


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


def test_a_token_whose_history_was_cut_off_is_excluded_and_counted(tmp_path):
    universe = make_universe(40, seed=9)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp_path / "raw")
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    plan = pipeline.Plan(launchpads=["pump-fun"], windows=[[NOW - 45 * DAY, NOW - 3600.0]], max_trade_pages=1)
    out = pipeline.pull(cg, plan, tmp_path / "raw", tmp_path / "work", round_tag="r1", workers=1, clock=lambda: NOW, log=lambda *_: None)
    store.close()
    plan.snapshot = out["pulled_to"]
    tokens, diag = pipeline.build(tmp_path / "raw", plan, QUOTES, tmp_path / "work")
    busy = [m for m, t in universe.items() if t["pad"] == "pump-fun" and len(t["trades"]) > 40 and t["t0"] < NOW - 3600]
    assert busy and diag["excluded"] == {"trade pages cut off": len(busy)}
    assert not set(busy) & set(tokens["token"])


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
