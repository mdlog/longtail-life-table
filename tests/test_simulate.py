import numpy as np

from longtail.simulate import (
    TRUTHS, classify_cohort, draw_truth, planted_outcome, run_check, verdict,
)


def test_classifier_reproduces_every_planted_outcome():
    rng = np.random.default_rng(11)
    for truth in TRUTHS[:2]:
        t_end, cause, followup = draw_truth(truth, 3000, rng, 60.0)
        duration, ended, cause_hat = classify_cohort(t_end, cause, followup, rng)
        exp_dur, exp_ended, exp_cause = planted_outcome(t_end, cause, followup)
        assert (ended == exp_ended).all()
        assert np.allclose(duration, exp_dur)
        assert (cause_hat == exp_cause).all()
        assert set(c for c in cause_hat if c) == {c for c, _ in truth.cause_mix} | {"never_reached_floor"}


def test_small_run_recovers_the_planted_survival_and_the_shortcuts_do_not():
    report = run_check(n_per_pad=2500, replications=25, seed=3)
    assert verdict(report) == []
    for name, entry in report["launchpads"].items():
        s30 = entry["survival"]["30d"]
        assert abs(s30["mean_estimate"] - s30["planted"]) < 0.004
        short = entry["shortcuts"]
        # Ignoring age overstates 30-day survival; looking only at old tokens understates it.
        assert short["alive_today_over_all_tokens"] > 1.2 * s30["planted"]
        assert short["alive_today_among_tokens_30d_or_older"] < 0.9 * s30["planted"]
