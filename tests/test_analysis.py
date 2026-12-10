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
