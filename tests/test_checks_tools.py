import numpy as np
import pandas as pd
import pytest

from longtail import audit, predict
from longtail.simulate import DAY


def test_wilson_interval():
    lo, hi = audit.wilson(50, 50)
    assert hi == pytest.approx(1.0) and 0.92 < lo < 0.94
    assert audit.wilson(0, 0) == (0.0, 1.0)


def test_hours_are_drawn_from_the_listed_windows_and_reproducibly():
    windows = [[0.0, 7200.0], [86400.0, 90000.0]]
    a, b = audit.draw_hours(windows, 2, seed=1), audit.draw_hours(windows, 2, seed=1)
    assert a == b and len(a) == 2
    assert set(a) <= {(0.0, 3600.0), (3600.0, 7200.0), (86400.0, 90000.0)}
    assert len(audit.draw_hours(windows, 10, seed=1)) == 3


def test_panel_agreement_compares_chain_units_with_rebuilt_units():
    readings = pd.DataFrame([
        {"pool": "c1", "age": 600, "real_quote_units": 10.0, "complete": False},
        {"pool": "c1", "age": 3600, "real_quote_units": 20.0, "complete": False},
        {"pool": "c2", "age": 600, "real_quote_units": 5.0, "complete": False},
        {"pool": "c3", "age": 600, "real_quote_units": 85.0, "complete": True},      # graduated: not compared
        {"pool": "zz", "age": 600, "real_quote_units": 1.0, "complete": False},      # not in the analysed set
    ])
    diag = pd.DataFrame([
        {"pool": "c1", "curve_units_at_ages": [10.1, 20.0, 0, 0, 0]},
        {"pool": "c2", "curve_units_at_ages": [9.0, 0, 0, 0, 0]},
        {"pool": "c3", "curve_units_at_ages": [85.0, 0, 0, 0, 0]},
    ])
    res = audit.panel_agreement(readings, diag)
    assert res["readings_compared"] == 3 and res["within_tolerance"] == 2
    assert res["agreement"] == pytest.approx(2 / 3) and res["worst"][0]["pool"] == "c2"


def test_prediction_is_conditional_on_what_is_already_known_and_scores_itself():
    rng = np.random.default_rng(3)
    n = 4000
    snapshot = 100 * DAY
    t0 = snapshot - rng.uniform(1.0, 60.0, n) * DAY
    life = rng.exponential(5.0, n)                       # days
    follow = (snapshot - DAY - t0) / DAY
    head = pd.DataFrame({
        "token": [f"t{i}" for i in range(n)], "launchpad": "pump-fun", "t0": t0,
        "ended": life < follow, "duration_days": np.minimum(life, follow),
    })
    target = snapshot + 2 * DAY
    pred = predict.make_prediction(head, snapshot, target, newest_days=4.0)
    pad = pred["launchpads"]["pump-fun"]
    young = head[head.t0 >= snapshot - 4 * DAY]
    assert pad["tokens"] == len(young) and len(pred["sha256"]) == 64
    assert all(pred["tokens"][t] == 0.0 for t in young[young.ended].token)          # already ended: predicted not alive
    truth = {tok: bool(l > (target - s) / DAY) for tok, l, s in zip(head.token, life, head.t0) if tok in pred["tokens"]}
    lo, hi = pad["interval90_alive"]
    assert lo - 5 <= sum(truth.values()) <= hi + 5
    sc = predict.score(pred, truth)
    assert sc["tokens_scored"] == len(young) and sc["brier"] < sc["brier_of_always_predicting_the_actual_share"]
