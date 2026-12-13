import numpy as np
import pytest
from lifelines import AalenJohansenFitter, KaplanMeierFitter

from longtail import survival as sv

from longtail.survival import (
    bootstrap_km, cumulative_incidence, cumulative_incidence_exact, effective_weights, holm, km_at, km_summary, logrank,
    zero_upper_bound,
)


def test_km_matches_a_hand_computed_example():
    # 6 tokens: ends at 1, 3, 3 days; censored at 2, 5, 5.  S(1)=5/6, S(3)=5/6*(2/4)=5/12.
    d = [1, 2, 3, 3, 5, 5]
    e = [1, 0, 1, 1, 0, 0]
    assert km_at(d, e, (1, 2.5, 3, 4)).tolist() == pytest.approx([5 / 6, 5 / 6, 5 / 12, 5 / 12])
    s = km_summary(d, e, horizons=(3,))
    assert s["horizons"][3]["survival"] == pytest.approx(5 / 12)
    assert s["horizons"][3]["ci_low"] < 5 / 12 < s["horizons"][3]["ci_high"]
    assert s["horizons"][3]["at_risk"] == 2


def test_ends_at_time_zero_drop_the_curve_at_the_origin():
    d = [0, 0, 0, 4, 8]
    e = [1, 1, 1, 0, 0]
    assert km_at(d, e, (0, 1)).tolist() == pytest.approx([0.4, 0.4])
    assert km_summary(d, e, horizons=(1,))["horizons"][1]["survival"] == pytest.approx(0.4)


def test_horizon_beyond_follow_up_is_reported_as_not_observable():
    s = km_summary([1, 2, 3], [1, 0, 0], horizons=(7, 30))
    assert s["horizons"][7] == {"observable": False} and s["horizons"][30] == {"observable": False}


def test_numpy_km_equals_lifelines_on_random_data_with_ties_and_weights():
    rng = np.random.default_rng(1)
    d = np.round(rng.exponential(5, 3000), 1)       # rounding forces ties
    e = rng.random(3000) < 0.7
    w = rng.integers(1, 4, 3000).astype(float)
    kmf = KaplanMeierFitter().fit(d, e, weights=w)
    hs = (0.5, 3.0, 7.0, 20.0)
    ref = [float(kmf.predict(h)) for h in hs]
    assert km_at(d, e, hs, weights=w).tolist() == pytest.approx(ref, rel=1e-10)


def test_exact_cumulative_incidence_matches_lifelines_when_there_are_no_ties():
    rng = np.random.default_rng(2)
    n = 1500
    d = rng.exponential(6, n) + np.arange(n) * 1e-7   # distinct times
    cause = rng.choice(["a", "b", None], n, p=[0.5, 0.3, 0.2]).tolist()
    exact = cumulative_incidence_exact(d, cause, horizons=(2.0, 10.0))
    codes = np.array([{"a": 1, "b": 2, None: 0}[c] for c in cause])
    for label, code in (("a", 1), ("b", 2)):
        ajf = AalenJohansenFitter(calculate_variance=False).fit(d, codes, event_of_interest=code)
        cif = ajf.cumulative_density_.iloc[:, 0]
        for h in (2.0, 10.0):
            ref = float(cif[cif.index <= h].iloc[-1])
            assert exact[label][h] == pytest.approx(ref, abs=1e-12)


def test_lifelines_route_with_tie_breaking_agrees_with_exact_at_one_second_resolution():
    # Real durations are whole seconds, with a large mass at zero. Ties between
    # different causes exist but are sparse, and the two routes must agree closely.
    rng = np.random.default_rng(3)
    n = 4000
    d = np.round(rng.exponential(6, n) * 86400) / 86400
    cause = rng.choice(["a", "b", None], n, p=[0.5, 0.3, 0.2]).tolist()
    zero = rng.random(n) < 0.3
    d[zero] = 0.0
    cause = ["a" if z else c for z, c in zip(zero, cause)]
    exact = cumulative_incidence_exact(d, cause, horizons=(3.0, 12.0))
    lib = cumulative_incidence(d, cause, horizons=(3.0, 12.0), with_intervals=True)
    for label in ("a", "b"):
        for h in (3.0, 12.0):
            row = lib[label][h]
            assert row["incidence"] == pytest.approx(exact[label][h], abs=1e-4)
            assert row["ci_low"] <= row["incidence"] <= row["ci_high"]


def test_under_heavy_ties_the_exact_route_is_order_free_and_the_library_route_is_close():
    # Whole-day durations put thousands of different-cause ends on the same instant.
    # The closed form treats them as simultaneous; lifelines must break the ties in
    # some order, which moves its answer slightly. The published cross-check reports
    # this gap; here it is bounded.
    rng = np.random.default_rng(3)
    n = 4000
    d = np.round(rng.exponential(6, n))
    cause = rng.choice(["a", "b", None], n, p=[0.5, 0.3, 0.2]).tolist()
    exact = cumulative_incidence_exact(d, cause, horizons=(3.0, 12.0))
    lib = cumulative_incidence(d, cause, horizons=(3.0, 12.0), with_intervals=False)
    for label in ("a", "b"):
        for h in (3.0, 12.0):
            assert lib[label][h]["incidence"] == pytest.approx(exact[label][h], abs=0.02)
    # Relabelling the causes must not change the exact answer.
    swapped = cumulative_incidence_exact(d, [{"a": "z", "b": "b", None: None}[c] for c in cause], horizons=(3.0,))
    assert swapped["z"][3.0] == pytest.approx(exact["a"][3.0], abs=1e-12)


def test_incidences_and_survival_add_up_to_one():
    rng = np.random.default_rng(4)
    d = np.round(rng.exponential(4, 2000), 2)
    cause = rng.choice(["a", "b", "c", None], 2000, p=[0.3, 0.3, 0.2, 0.2]).tolist()
    ended = [c is not None for c in cause]
    cif = cumulative_incidence_exact(d, cause, horizons=(5.0,))
    total = sum(v[5.0] for v in cif.values()) + km_at(d, ended, (5.0,))[0]
    assert total == pytest.approx(1.0, abs=1e-12)


def test_holm_adjustment():
    adj = holm({"x": 0.01, "y": 0.04, "z": 0.03})
    assert adj["x"] == pytest.approx(0.03)
    assert adj["z"] == pytest.approx(0.06)
    assert adj["y"] == pytest.approx(0.06)           # monotone: not below the previous one


def test_logrank_separates_different_groups_and_not_identical_ones():
    rng = np.random.default_rng(5)
    n = 1500
    d = np.concatenate([rng.exponential(3, n), rng.exponential(3, n), rng.exponential(6, n)])
    e = np.ones(3 * n, bool)
    g = np.array(["same1"] * n + ["same2"] * n + ["slow"] * n)
    r = logrank(d, e, g)
    assert r["overall_p"] < 1e-6
    p = {(x["a"], x["b"]): x["p_holm"] for x in r["pairwise"]}
    assert p[("same1", "same2")] > 0.05
    assert p[("same1", "slow")] < 1e-6 and p[("same2", "slow")] < 1e-6


def test_bootstrap_interval_brackets_the_estimate_and_is_reproducible():
    rng = np.random.default_rng(6)
    d = rng.exponential(10, 800)
    e = rng.random(800) < 0.8
    a = bootstrap_km(d, e, horizons=(7.0,), n_boot=300, seed=7)
    b = bootstrap_km(d, e, horizons=(7.0,), n_boot=300, seed=7)
    est = km_at(d, e, (7.0,))[0]
    assert a == b
    assert a[7.0]["ci_low"] < est < a[7.0]["ci_high"]


def test_weights_standing_for_many_launches_do_not_narrow_the_interval_or_the_test():
    rng = np.random.default_rng(3)
    d = np.round(rng.exponential(3, 600), 2)
    e = rng.random(600) < 0.8
    w = rng.choice([1.0, 2.0, 3.0], 600)
    a = km_summary(d, e, effective_weights(w), horizons=(2,))["horizons"][2]
    b = km_summary(d, e, effective_weights(w * 5000), horizons=(2,))["horizons"][2]
    assert a["survival"] == pytest.approx(b["survival"]) and a["ci_low"] == pytest.approx(b["ci_low"]) and a["ci_high"] == pytest.approx(b["ci_high"])
    # the interval is about as wide as with equal weights on the same 600 tokens, not 5,000 times narrower
    u = km_summary(d, e, horizons=(2,))["horizons"][2]
    assert 0.8 < (a["ci_high"] - a["ci_low"]) / (u["ci_high"] - u["ci_low"]) < 1.5
    g = np.array(["a"] * 300 + ["b"] * 300)
    assert logrank(d, e, g, w)["overall_p"] == pytest.approx(logrank(d, e, g, w * 5000)["overall_p"])
    # effective size: equal weights give n, unequal ones less
    assert effective_weights(np.full(10, 7.0)).sum() == pytest.approx(10)
    assert effective_weights(np.array([1.0] * 9 + [10.0])).sum() < 10


def test_a_curve_that_reached_zero_is_read_as_zero_only_where_tokens_could_have_been_followed():
    d, e = [0, 0, 0.5, 1.2, 2.0], [1, 1, 1, 1, 1]
    s = km_summary(d, e, horizons=(7, 30), followed={7: 5, 30: 0})
    assert s["horizons"][7]["observable"] and s["horizons"][7]["survival"] == 0.0
    assert s["horizons"][7]["ci_high"] == pytest.approx(zero_upper_bound(5)) == pytest.approx(1 - 0.025 ** 0.2)
    assert s["horizons"][30] == {"observable": False}
    # one token still alive at the cut-off: the curve never reaches zero, nothing past it is read
    s = km_summary([0, 0.5, 2.0], [1, 1, 0], horizons=(7,), followed={7: 3})
    assert s["horizons"][7] == {"observable": False}


def test_the_interval_with_weights_is_greenwoods_on_the_weighted_counts_as_r_computes_it():
    """Found on 13 Dec 2026 by recomputing in R (scripts/r_crosscheck.R). lifelines cuts the weighted
    number at risk down to a whole number inside its variance, so with sampling weights its interval
    came out wider than Greenwood's formula gives. The reference values are R's
    survfit(Surv(d, e) ~ 1, weights = w, conf.type = "log-log", robust = FALSE), survival 3.7.0."""
    d = [0, 0, 0.5, 1, 2, 2, 3, 4, 5, 6, 6, 8]
    e = [1, 1, 1, 0, 1, 1, 0, 1, 1, 0, 1, 0]
    w = [0.5, 1.5, 1.2, 0.7, 2.1, 0.4, 1.0, 0.9, 1.3, 0.6, 1.7, 0.8]
    from_r = {
        0: (0.84251968503937, 0.503420952414613, 0.958118644087715),
        1: (0.748031496062992, 0.418236487336968, 0.907843079661031),
        2: (0.535522548317824, 0.23541190295606, 0.763652617284555),
        4: (0.444584757094042, 0.163833450171466, 0.695408230353669),
        6: (0.141458786348104, 0.0143662520741793, 0.405960701475871),
    }
    out = sv.km_summary(d, e, weights=np.array(w), horizons=tuple(float(h) for h in from_r))["horizons"]
    curve = sv.km_curve(d, e, weights=np.array(w)).set_index("t")
    for h, (s, lo, hi) in from_r.items():
        assert out[float(h)]["survival"] == pytest.approx(s, abs=1e-12)
        assert out[float(h)]["ci_low"] == pytest.approx(lo, abs=1e-9)
        assert out[float(h)]["ci_high"] == pytest.approx(hi, abs=1e-9)
        assert curve.loc[float(h), "ci_low"] == pytest.approx(lo, abs=1e-9) and curve.loc[float(h), "ci_high"] == pytest.approx(hi, abs=1e-9)
    # without weights nothing changes: the same numbers as lifelines, and as R (survfit, conf.type = "log-log")
    plain = sv.km_summary(d, e, horizons=(0.0, 6.0))["horizons"]
    assert (plain[0.0]["ci_low"], plain[0.0]["ci_high"]) == pytest.approx((0.4817149421953789, 0.955509365728065), abs=1e-9)
    assert (plain[6.0]["ci_low"], plain[6.0]["ci_high"]) == pytest.approx((0.0363250744099323, 0.511119490168810), abs=1e-9)
    kmf = sv.km_fit(d, e)
    assert plain[6.0]["ci_low"] == pytest.approx(sv._step_at(kmf.confidence_interval_survival_function_.iloc[:, 0], 6.0), abs=1e-12)
