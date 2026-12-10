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


def test_prediction_extends_the_curve_past_the_longest_follow_up_instead_of_holding_it_flat():
    rng = np.random.default_rng(5)
    n = 6000
    snapshot = 100 * DAY
    t0 = snapshot - rng.uniform(1.0, 7.0, n) * DAY            # nobody followed for more than 6 days
    life = rng.exponential(3.0, n)
    follow = (snapshot - DAY - t0) / DAY
    head = pd.DataFrame({"token": [f"t{i}" for i in range(n)], "launchpad": "pump-fun", "t0": t0, "ended": life < follow, "duration_days": np.minimum(life, follow)})
    target = snapshot + 5 * DAY                                # the young tokens are 6 to 8 days old by then
    pred = predict.make_prediction(head, snapshot, target, newest_days=2.0)
    pad = pred["launchpads"]["pump-fun"]
    assert pad["ages_at_target_beyond_the_curve"] > 0 and 0.2 < pad["tail_hazard_per_day"] < 0.5     # true hazard 1/3 a day
    truth = {tok: bool(l > (target - s) / DAY) for tok, l, s in zip(head.token, life, head.t0) if tok in pred["tokens"]}
    lo, hi = pad["interval90_alive"]
    assert lo - 5 <= sum(truth.values()) <= hi + 5


def test_clean_machine_verdict():
    from longtail.checks import clean_machine_verdict

    def run(i, sha, conclusion, status="completed"):
        return {"databaseId": i, "headSha": sha, "status": status, "conclusion": conclusion, "createdAt": f"2026-12-10T0{i}:00:00Z", "url": f"u{i}"}

    covers = lambda sha: sha != "old"
    runs = [run(1, "old", "failure"), run(2, "a", "cancelled"), run(3, "b", "success"), run(4, "c", "success")]
    v = clean_machine_verdict(runs, covers)
    assert v["status"] == "passed" and v["completed_runs"] == 2 and v["matched"] == 2 and v["latest"]["databaseId"] == 4
    v = clean_machine_verdict(runs + [run(5, "d", "failure")], covers)
    assert v["status"] == "failed" and v["failed_runs"] == [5]
    v = clean_machine_verdict([run(1, "old", "success"), run(6, "e", None, status="in_progress")], covers)
    assert v["status"] == "pending" and v["latest"] is None
