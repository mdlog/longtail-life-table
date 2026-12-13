"""The analysis on simulated tokens whose true survival is known."""

import json

import numpy as np
import pandas as pd
import pytest

from longtail import analysis
from longtail.outcomes import outcome_rows
from longtail.simulate import DAY, TRUTHS, W, draw_truth, synth_history


@pytest.fixture(scope="module")
def tokens():
    rng = np.random.default_rng(7)
    rows = []
    sizes = {"pad_a": 2500, "pad_b": 2500, "pad_c": 120}      # pad_c is under the 200-token rule
    for truth in TRUTHS:
        t_end, cause, followup = draw_truth(truth, sizes[truth.name], rng, 60.0)
        for i in range(len(t_end)):
            events, observable = synth_history(float(t_end[i]), cause[i], float(followup[i]), rng)
            rows += outcome_rows(f"{truth.name}-{i}", truth.name, 0.0, events, followup[i] + W, lp_observable=observable)
    return pd.DataFrame(rows)


@pytest.fixture(scope="module")
def result(tokens):
    return analysis.analyse(tokens, {"snapshot_utc": "simulated"}, n_boot=200)


def test_all_24_cells_are_present_and_the_headline_is_the_committed_one(result):
    assert len(result["cells"]) == 24 == len(analysis.grid())
    assert result["headline_cell"] == "F5000_W24h_excl"
    assert result["cells"]["F5000_W24h_excl"]["settings"] == {"floor_usd": 5000.0, "silence_h": 24, "anomalous_included": False}


def test_headline_survival_recovers_the_planted_values(result):
    head = result["cells"][result["headline_cell"]]["launchpads"]
    for truth in TRUTHS[:2]:
        for h in (7, 30):
            s = head[truth.name]["survival"][str(h)]
            planted = truth.survival(h)
            assert s["observable"] and s["ci_low"] <= s["survival"] <= s["ci_high"]
            assert s["ci_low"] - 0.01 <= planted <= s["ci_high"] + 0.01
            assert s["bootstrap"]["ci_low"] <= s["survival"] <= s["bootstrap"]["ci_high"]


def test_small_launchpad_is_pooled_as_other_and_named(result):
    assert result["meta"]["pooled_as_other"] == ["pad_c"]
    head = result["cells"][result["headline_cell"]]
    assert set(head["launchpads"]) == {"pad_a", "pad_b", "other"}
    assert head["launchpads"]["other"]["n"] == 120
    assert head["ordering_30d"] == ["pad_b", "pad_a"]            # "other" is never ranked


def test_causes_add_up_with_survival(result):
    for name, g in result["cells"][result["headline_cell"]]["launchpads"].items():
        for h in ("7", "30"):
            if not g["survival"][h]["observable"]:
                # nobody was followed that far: nothing is reported, nothing is extrapolated
                assert name == "other" and all(g["incidence_exact"][c][h] is None for c in g["incidence_exact"])
                continue
            total = sum(g["incidence_exact"][c][h] for c in g["incidence_exact"])
            assert total + g["survival"][h]["survival"] == pytest.approx(1.0, abs=1e-5)
            # lifelines and the closed form agree
            for c, v in g["incidence"].items():
                assert v[h]["incidence"] == pytest.approx(g["incidence_exact"][c][h], abs=2e-3)
        assert g["at_risk"]["0"] == g["n"] and g["curve"][0][0] == 0.0


def test_conclusion_follows_the_committed_rule(result):
    c = result["conclusion"]
    assert c["headline_significant"] is True and c["cells_checked"] == 24
    assert c["separates"] == (c["headline_significant"] and not c["cells_where_30d_ordering_differs"])
    assert c["pairs"] == [{"a": "pad_a", "b": "pad_b", "p_holm": c["pairs"][0]["p_holm"], "significant": True, "same_order_in_every_cell": True, "separated": True}]
    assert c["separated_pairs"] == [["pad_a", "pad_b"]]


def test_identical_launchpads_are_reported_as_not_separated():
    rng = np.random.default_rng(11)
    rows = []
    for name in ("pad_x", "pad_y"):
        t_end, cause, followup = draw_truth(TRUTHS[0], 800, rng, 60.0)
        for i in range(len(t_end)):
            events, observable = synth_history(float(t_end[i]), cause[i], float(followup[i]), rng)
            rows += outcome_rows(f"{name}-{i}", name, 0.0, events, followup[i] + W, lp_observable=observable)
    res = analysis.analyse(pd.DataFrame(rows), {}, n_boot=50)
    assert res["conclusion"]["separates"] is False and res["conclusion"]["separated_pairs"] == []


def test_result_is_plain_json_and_rebuilds_identically(tokens, result):
    text = json.dumps(result, sort_keys=True)
    assert "NaN" not in text
    again = analysis.analyse(tokens.sample(frac=1.0, random_state=3), {"snapshot_utc": "simulated"}, n_boot=200)
    assert json.dumps(again, sort_keys=True) == text            # row order does not matter


def test_too_young_tokens_drop_out_of_wide_window_cells(tokens):
    n24 = tokens[(tokens.silence_h == 24) & (tokens.floor_usd == 5000) & ~tokens.anomalous_included].token.nunique()
    n168 = tokens[(tokens.silence_h == 168) & (tokens.floor_usd == 5000) & ~tokens.anomalous_included].token.nunique()
    assert n168 < n24


def test_the_obvious_recipe_is_set_beside_ours_on_the_same_tokens():
    """The recipe anyone would reach for first: a token is alive today when the API's total pool
    reserve for it is at least the floor and it traded in the last day. On the same tokens and at
    the same moment, how far is that from what this study counts as alive?"""
    from longtail import report

    at = 1_800_000_000.0
    rows = []
    def token(i, pad, ended, cause, reserve, hours_since_trade, weight=1.0, alive=None):
        rows.append({"token": f"{pad}{i}", "launchpad": pad, "weight": weight, "ended": ended, "cause": cause, "alive_at_snapshot": (not ended) if alive is None else alive,
                     "reported_total_reserve_usd": reserve, "last_trade_reported": None if hours_since_trade is None else at - hours_since_trade * 3600.0, "status_at": at})
    for i in range(300):        # launchpad A: 10% alive by ours; the recipe also counts tokens whose reserve is mostly the token's own side
        ours_alive, padded = i < 30, 30 <= i < 90
        token(i, "A", not ours_alive, None if ours_alive else ("never_reached_floor" if padded else "trading_stopped"),
              12_000.0 if ours_alive else (6_000.0 if padded else 9_000.0), 2 if ours_alive or padded else 40)
    for i in range(300):        # launchpad B: one token alive by ours that the recipe misses (its trade is older than a day in the status)
        token(i, "B", i != 0, None if i == 0 else "never_reached_floor", 20_000.0 if i == 0 else 1_800.0, 30 if i == 0 else None)
    df = pd.DataFrame(rows)
    # what is compared is alive at the snapshot, not "not yet ended": a token that fell below the floor in the last
    # window before the snapshot is censored, not alive. One such token on a third launchpad, counted alive by the recipe:
    fell = pd.DataFrame([{"token": "C0", "launchpad": "C", "weight": 1.0, "ended": False, "cause": None, "alive_at_snapshot": False,
                          "reported_total_reserve_usd": 8_000.0, "last_trade_reported": at - 3600.0, "status_at": at}])
    # one token alive by ours among many alive by the recipe: many resamples leave ours at none, so no upper bound
    few = pd.DataFrame([{"token": f"D{i}", "launchpad": "D", "weight": 1.0, "ended": i > 0, "cause": None if i == 0 else "never_reached_floor",
                         "alive_at_snapshot": i == 0, "reported_total_reserve_usd": 8_000.0 if i < 6 else 0.0, "last_trade_reported": at - 3600.0, "status_at": at}
                        for i in range(40)])
    d = report.obvious_recipe(few[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], few[["token", "reported_total_reserve_usd", "last_trade_reported", "status_at"]], n_boot=400)["groups"]["all"]
    assert d["ratio"]["value"] == pytest.approx(6.0) and d["ratio"]["ci95"][1] is None and d["ratio"]["ci95"][0] >= 1.0
    assert d["ratio"]["resamples_where_this_study_counts_none"] > 0.025 * 400
    c = report.obvious_recipe(fell[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], fell[["token", "reported_total_reserve_usd", "last_trade_reported", "status_at"]], n_boot=20)["groups"]["all"]
    assert c["ours"]["alive"] == 0 and c["obvious"]["alive"] == 1 and c["obvious_alive_ours_not_alive"] == {"below_the_floor_at_the_snapshot_not_yet_ended": 1}
    out = report.obvious_recipe(df[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], df[["token", "reported_total_reserve_usd", "last_trade_reported", "status_at"]], n_boot=300)
    a, b = out["groups"]["A"], out["groups"]["B"]
    assert a["tokens"] == 300 and a["obvious"]["alive"] == 90 and a["ours"]["alive"] == 30
    assert a["obvious"]["share"] == pytest.approx(0.30) and a["ours"]["share"] == pytest.approx(0.10)
    assert a["difference"]["share"] == pytest.approx(0.20) and a["difference"]["ci95"][0] > 0.15 and a["difference"]["ci95"][1] < 0.25
    assert a["ratio"]["value"] == pytest.approx(3.0)
    assert a["obvious_alive_ours_not_alive"] == {"never_reached_floor": 60} and a["ours_alive_obvious_dead"] == 0
    assert a["obvious"]["ci95"][0] < 0.30 < a["obvious"]["ci95"][1]
    assert b["obvious"]["alive"] == 0 and b["ours"]["alive"] == 1 and b["ours_alive_obvious_dead"] == 1 and b["ratio"]["value"] == 0.0
    assert out["groups"]["all"]["tokens"] == 600 and out["groups"]["all"]["obvious"]["alive"] == 90
    assert out["no_reported_reserve"] == 0
    gone = df.assign(reported_total_reserve_usd=df["reported_total_reserve_usd"].where(df["token"] != "A0"))
    assert report.obvious_recipe(df[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], gone[["token", "reported_total_reserve_usd", "last_trade_reported", "status_at"]], n_boot=50)["no_reported_reserve"] == 1
    # tables written before the reserve was recorded have nothing to compare
    assert report.obvious_recipe(df[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], df[["token"]]) is None
    # how long after the snapshot each token's status was read is published beside the comparison
    assert "status_read_after_snapshot_min" not in out
    lag = report.obvious_recipe(df[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], df[["token", "reported_total_reserve_usd", "last_trade_reported", "status_at"]],
                                n_boot=50, snapshot=float(df["status_at"].min()) - 120.0)["status_read_after_snapshot_min"]
    assert lag["min"] == pytest.approx(2.0) and lag["min"] <= lag["median"] <= lag["max"]
    # a status older than the snapshot (not asked again in the last round) is judged at the snapshot, and counted:
    # the recipe then depends on no clock but the snapshot's
    head, diag = df[["token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot"]], df[["token", "reported_total_reserve_usd", "last_trade_reported", "status_at"]]
    late = report.obvious_recipe(head, diag, n_boot=50, snapshot=at + 30 * 3600.0)
    assert late["status_read_before_snapshot"] == 600 and "status_read_after_snapshot_min" not in late
    assert late["groups"]["A"]["obvious"]["alive"] == 0           # their last trade, 2 hours before the status, is 32 hours before the snapshot
    stale = diag.assign(status_at=at - 400 * 86400.0)
    assert report.obvious_recipe(head, stale, n_boot=50, snapshot=at)["groups"]["A"]["obvious"]["alive"] == 90
    assert report.obvious_recipe(head, diag, n_boot=50, snapshot=at - 60.0)["status_read_before_snapshot"] == 0
