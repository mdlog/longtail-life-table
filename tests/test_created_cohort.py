"""pump.fun launches taken from the chain: every creation counted, a fixed random sample per day, outcomes from the API."""

import httpx
import numpy as np
import pytest

from fake_api import NOW, SOL, FakeCoinGecko, make_universe
from fake_rpc import FakeNode
from longtail import chain, pipeline
from longtail.cg import CoinGecko
from longtail.lifecycle import UNOBSERVED, Params, classify
from longtail.simulate import DAY, TRUTHS, W
from longtail.store import RawStore

QUOTES = {SOL: "SOL"}
START, END = (NOW // DAY - 38) * DAY, (NOW // DAY - 2) * DAY          # 36 whole UTC days
PER_DAY = 12


def _world(tmp, per_day=PER_DAY):
    universe = make_universe(900, seed=11, pads=(("pump-fun", TRUTHS[0]),))
    rng = np.random.default_rng(4)
    creations = [{"t": t["t0"], "signature": f"sig{m}", "mint": m, "curve": t["curve"], "err": None} for m, t in universe.items()]
    # failed transactions, which are not launches, and two launches the API has never heard of
    creations += [{"t": float(x), "signature": f"failed{i}", "mint": f"F{i}", "curve": f"F{i}Curve", "err": {"InstructionError": [0, "Custom"]}} for i, x in enumerate(rng.uniform(START, END, 60))]
    creations += [{"t": START + 3.5 * DAY + i, "signature": f"sigGhost{i}", "mint": f"Ghost{i}", "curve": f"Ghost{i}Curve", "err": None} for i in range(2)]
    node = FakeNode(creations, NOW, page_size=100)
    api = FakeCoinGecko(universe)
    store = RawStore(tmp / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    rpc = chain.Rpc(store, url="http://node.test", per_second=1e9, sleep=lambda s: None, client=httpx.Client(transport=node.transport()))
    plan = pipeline.Plan(launchpads=[], windows=[], created_windows=[[START, END]], created_per_day=per_day)
    return universe, creations, node, api, store, cg, rpc, plan


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("created")
    universe, creations, node, api, store, cg, rpc, plan = _world(tmp)
    out = pipeline.pull(cg, plan, tmp / "raw", tmp / "work", round_tag="r1", workers=4, clock=lambda: NOW, log=lambda *_: None, rpc=rpc)
    store.close()
    plan.snapshot = out["pulled_to"]
    tokens, diag = pipeline.build(tmp / "raw", plan, QUOTES, tmp / "work", cohort="created")
    return {"tmp": tmp, "universe": universe, "creations": creations, "node": node, "api": api, "plan": plan, "tokens": tokens, "diag": diag, "cg": cg, "rpc": rpc}


def _day(node, c):
    slot = next(x["slot"] for x in node.txs if x["signature"] == c["signature"])
    return node.time_of(slot) // DAY


def test_every_creation_of_every_whole_day_is_counted_and_failed_transactions_are_not(run):
    node, info = run["node"], run["diag"]["chain_listing"]
    inside = [c for c in run["creations"] if START <= node.time_of(next(x["slot"] for x in node.txs if x["signature"] == c["signature"])) < END]
    assert info["windows"] == [{"start": START, "end": END, "complete": True, "pages": info["windows"][0]["pages"]}]
    assert info["windows"][0]["pages"] > 5                                   # the listing really was paged
    assert info["launches"] == sum(c["err"] is None for c in inside)
    assert info["failed_transactions"] == sum(c["err"] is not None for c in inside)
    assert len(info["days"]) == 36 and all(d["sampled"] == min(PER_DAY, d["created"]) == d["resolved"] for d in info["days"])
    assert run["diag"]["cohort_tokens"] == info["launches"]


def test_the_sample_is_a_fixed_draw_and_its_weights_add_up_to_the_launch_count(run):
    a, _ = pipeline.parse_created(run["tmp"] / "raw", run["plan"])
    b, _ = pipeline.parse_created(run["tmp"] / "raw", run["plan"])
    assert a.equals(b)
    assert a["weight"].sum() == pytest.approx(run["diag"]["chain_listing"]["launches"])
    other = pipeline.Plan(launchpads=[], windows=[], created_windows=[[START, END]], created_per_day=PER_DAY, seed=run["plan"].seed + 1)
    assert set(pipeline.created_sample_signatures(run["tmp"] / "raw", other)) != set(pipeline.created_sample_signatures(run["tmp"] / "raw", run["plan"]))
    # the draw does not favour early or late launches within a day
    frac = ((a["t0"] % DAY) / DAY)
    assert 0.42 < frac.mean() < 0.58


def test_a_launch_the_api_does_not_know_is_counted_as_excluded_not_dropped_silently(run):
    sampled = set(pipeline.parse_created(run["tmp"] / "raw", run["plan"])[0]["token"])
    ghosts = {m for m in sampled if m.startswith("Ghost")}
    assert run["diag"]["excluded"].get("no status row", 0) == len(ghosts)
    assert run["diag"]["analysed_tokens"] == run["diag"]["sampled_tokens"] - len(ghosts)


def test_each_sampled_launch_gets_the_outcome_planted_in_its_history(run):
    head = run["tokens"][(run["tokens"].floor_usd == 5000) & (run["tokens"].silence_h == 24) & ~run["tokens"].anomalous_included].set_index("token")
    checked = 0
    for mint, row in head.iterrows():
        t = run["universe"][mint]
        truth = classify(0.0, t["events"], t["followup"] + W, Params(), lp_observable=t["observable"])
        if t["cause"] == UNOBSERVED and t["t_end"] < t["followup"] + W:
            continue
        checked += 1
        assert row["ended"] == truth.ended, mint
        assert row["cause"] == truth.cause, mint
        # launch time is the creation block's time, in whole seconds
        assert row["duration_days"] * DAY == pytest.approx(truth.duration_s, abs=2.0), mint
    assert checked > 300


def test_a_second_pull_asks_the_node_for_nothing_it_already_has(run):
    before = list(run["node"].calls)
    pipeline.pull(run["cg"], run["plan"], run["tmp"] / "raw", run["tmp"] / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None, rpc=run["rpc"])
    new = run["node"].calls[len(before):]
    assert "getSignaturesForAddress" not in new and "getTransaction" not in new


def test_an_interrupted_listing_resumes_and_a_listing_with_a_hole_is_not_used(tmp_path):
    universe, creations, node, api, store, cg, rpc, plan = _world(tmp_path)
    progress = pipeline.Progress(tmp_path / "work" / "created_progress.jsonl")
    key = f"created_pages|{int(START)}|{int(END)}"
    # stop after three pages
    res = chain.list_creation_pages(rpc, int(START), int(END), run="a", page_limit=3, on_page=lambda x: progress.mark(key, **x))
    store.flush()
    assert not res["complete"]
    assert not pipeline.created_listing(tmp_path / "raw", plan)["windows"][0]["complete"]
    assert pipeline.created_listing(tmp_path / "raw", plan)["days"] == {}
    # resume: the same run continues from the last page that was stored
    out = pipeline.pull_created(rpc, plan, tmp_path / "raw", tmp_path / "work", clock=lambda: NOW, log=lambda *_: None)
    store.close()
    listing = pipeline.created_listing(tmp_path / "raw", plan)
    assert listing["windows"][0]["complete"] and out["sampled"] == sum(len(d["sampled"]) for d in listing["days"].values())
    expected = sum(1 for c in node.txs if c.get("err") is None and START <= node.time_of(c["slot"]) < END)
    assert sum(d["created"] for d in listing["days"].values()) == expected


def test_a_window_that_is_not_over_yet_waits_for_a_later_run(tmp_path):
    universe, creations, node, api, store, cg, rpc, plan = _world(tmp_path)
    plan.created_windows = [[START, END], [END, END + 5 * DAY]]            # the second ends after "now"
    out = pipeline.pull_created(rpc, plan, tmp_path / "raw", tmp_path / "work", clock=lambda: NOW, log=lambda *_: None)
    store.close()
    assert out["windows_listed"] == 1
    listing = pipeline.created_listing(tmp_path / "raw", plan)
    assert [w["complete"] for w in listing["windows"]] == [True, False]
    assert all(START <= d * DAY < END for d in listing["days"])


def test_one_token_in_fifty_is_pulled_to_the_snapshot_whatever_its_last_trade():
    t0, now = NOW - 30 * DAY, NOW
    assert pipeline.trades_end(t0, now, t0 + 120, control=True) == now
    assert pipeline.trades_end(t0, now, None, control=True) == now
    picked = sum(pipeline.is_control(f"mint{i}") for i in range(20_000))
    assert 850 < picked < 1150


def test_a_token_that_left_its_launch_pool_is_pulled_to_the_snapshot():
    base = {"at": NOW, "last_trade": NOW - 5 * DAY, "completed": False, "completed_at": None, "destination_pool": None, "pools": {"curve": "pump-fun"}, "volume_h24": 0.0}
    assert not pipeline.needs_full_history(base)
    assert not pipeline.needs_full_history(None)
    assert pipeline.needs_full_history({**base, "completed": True})
    assert pipeline.needs_full_history({**base, "completed_at": NOW - 5 * DAY})
    assert pipeline.needs_full_history({**base, "destination_pool": "amm"})
    assert pipeline.needs_full_history({**base, "pools": {"curve": "pump-fun", "amm": "pumpswap"}})
    assert pipeline.needs_full_history({**base, "pools": {}})
    # volume in the last day that a five-day-old last trade cannot explain
    assert pipeline.needs_full_history({**base, "volume_h24": 12.0})
    assert not pipeline.needs_full_history({**base, "volume_h24": 12.0, "last_trade": NOW - 3600})


def test_both_cohorts_are_published_side_by_side_with_the_cross_check_between_the_two_lists(tmp_path):
    import json

    from fake_api import ANY_AGE, PADS
    from longtail import report

    universe = make_universe(500, seed=21)                                    # pump-fun and meteora-dbc
    creations = [{"t": t["t0"], "signature": f"sig{m}", "mint": m, "curve": t["curve"], "err": None} for m, t in universe.items() if t["pad"] == "pump-fun"]
    node, api = FakeNode(creations, NOW, page_size=200), FakeCoinGecko(universe)
    store = RawStore(tmp_path / "raw", flush_rows=400)
    cg = CoinGecko(store, api_key="CG-fake", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    rpc = chain.Rpc(store, url="http://node.test", per_second=1e9, sleep=lambda s: None, client=httpx.Client(transport=node.transport()))
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 45 * DAY, NOW - 3600.0]], created_windows=[[START, END]], created_per_day=8, **ANY_AGE)
    out = pipeline.pull(cg, plan, tmp_path / "raw", tmp_path / "work", round_tag="r1", workers=4, clock=lambda: NOW, log=lambda *_: None, rpc=rpc)
    store.close()
    plan.snapshot = out["pulled_to"]
    plan.save(tmp_path / "plan.json")
    (tmp_path / "quotes.json").write_text(json.dumps({"solana": {SOL: "SOL"}, "solana_committed": [SOL]}))
    result, tokens, diag = report.build_results(tmp_path / "raw", tmp_path / "plan.json", tmp_path / "work", quotes_path=tmp_path / "quotes.json", manifest_path=tmp_path / "none.json", n_boot=50)
    assert result["meta"]["cohort"] == "listed" and set(result["cells"][result["headline_cell"]]["launchpads"]) == {"pump-fun", "meteora-dbc"}
    chain_block = result["pump_fun_all_launches"]
    assert chain_block["meta"]["cohort"] == "created" and list(chain_block["cells"][chain_block["headline_cell"]]["launchpads"]) == ["pump-fun"]
    assert chain_block["audit"]["chain_listing"]["launches"] == sum(1 for c in node.txs if START <= node.time_of(c["slot"]) < END)
    assert chain_block["audit"]["analysed_share_of_launches"] == pytest.approx(1.0)
    x = result["two_launch_lists"]
    assert x["pool_list"]["n"] > x["chain_list_every_launch"]["n"] > 100
    # the stand-in pool list carries every launch, so the chain sample must agree with it within sampling error
    a, b = x["pool_list"]["7"], x["chain_list_every_launch"]["7"]
    assert a["observable"] and b["observable"]
    assert b["ci95"][0] - 0.02 <= a["alive"] <= b["ci95"][1] + 0.02
    assert set(tokens["cohort"]) == {"listed", "created"} and set(diag["cohort"]) == {"listed", "created"}
    # a machine that has only the token tables computes exactly the same results
    tables = tmp_path / "work" / "tables"
    assert {p.name for p in tables.iterdir()} == {f"{c}_{f}" for c in ("listed", "created") for f in ("tokens.parquet", "diagnostics.parquet", "facts.json", "rows_only_headline.parquet")}
    again, _, _ = report.results_from_tables(tables, tmp_path / "plan.json", quotes_path=tmp_path / "quotes.json", manifest_path=tmp_path / "none.json", n_boot=50)
    assert report.differences(result, again) == []
    assert set(report.tables_manifest(tables)) == {p.name for p in tables.iterdir()}
    json.dumps(result)                                                         # everything published is plain JSON
    # the control sample for the last-trade rule: no trade after the reported last trade in a consistent source
    rule = result["audit"]["last_trade_field"]
    assert not rule["full_history_round"] and rule["tokens_checked"] > 5 and rule["of_those_with_a_trade_row_after_it"] == 0
    assert rule["tokens_that_left_their_launch_pool"] > 10
    # what was squared with the reported balances is counted, and the headline is there from rows alone too
    assert result["audit"]["balances"]["tokens_with_a_pool_that_had_no_reported_balance"] == 0
    assert result["audit"]["balances"]["tokens_with_an_unseen_withdrawal"] > 0
    alone, meta = result["variants"]["rows_only"], result["variants"]["rows_only_meta"]
    assert set(alone) == set(result["cells"][result["headline_cell"]]["launchpads"]) and meta["tokens_compared"] == result["meta"]["tokens"]
    assert 0 < meta["tokens_with_a_different_outcome"] < 0.2 * meta["tokens_compared"]


def test_check_a_sets_the_chain_against_the_pool_list_and_asks_the_chain_whether_each_missed_launch_traded(tmp_path):
    from fake_api import ANY_AGE
    from longtail import audit

    universe, creations, node, api, store, cg, rpc, _ = _world(tmp_path)
    plan = pipeline.Plan(launchpads=["pump-fun"], windows=[[START, END]], created_windows=[[START, END]], created_per_day=10_000,
                         **{**ANY_AGE, "list_slice_s": {"pump-fun": 4 * DAY}})
    # the pool list misses five launches that traded and the two the API never heard of
    dropped = sorted(m for m, t in universe.items() if t["trades"])[:5]
    for m in dropped:
        del api.pools[universe[m]["curve"]]
    node.curve_activity = {universe[m]["curve"]: 3 for m in dropped}
    node.curve_activity["Ghost0Curve"] = 2                 # one ghost traded, the other never did
    pipeline.pull(cg, plan, tmp_path / "raw", tmp_path / "work", round_tag="r1", workers=2, clock=lambda: NOW, log=lambda *_: None, rpc=rpc, stages=("lists", "created"))
    store.flush()
    listed = pipeline.parse_cohort(tmp_path / "raw", plan)
    res = audit.coverage_from_chain(tmp_path / "raw", plan, listed, rpc, hours=10_000)
    store.close()
    hours = res["hours"]
    inside = [c for c in creations if c["err"] is None and any(h["start"] <= node.time_of(node.txs[node.by_sig[c["signature"]]]["slot"]) < h["end"] for h in hours)]
    assert res["onchain_creations"] == len(inside) == res["sampled_creations"]
    missed = {m["token"] for m in res["missing"]}
    assert missed == ({m for m in dropped} | {"Ghost0", "Ghost1"}) & {c["mint"] for c in inside}
    assert res["missing_that_traded_on_chain"] == len(missed - {"Ghost1"}) and res["missing_never_traded"] == int("Ghost1" in missed)
    assert res["coverage_of_launches_that_traded"] == pytest.approx(res["sampled_found_in_coingecko"] / (res["sampled_found_in_coingecko"] + res["missing_that_traded_on_chain"]))
    assert res["coingecko_pools"] == res["sampled_found_in_coingecko"]          # every launch drawn: the two counts agree
