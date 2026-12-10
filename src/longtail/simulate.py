"""Check 6d: does the method recover a survival rate that was planted in advance?

Synthetic launchpads are given a known truth: a share of tokens that never
reach the liquidity floor, a Weibull time-to-end for the rest, and a fixed mix
of causes. From that truth the check

1. writes a full event history for every token (buys, sells, deposits,
   withdrawals) that produces the planted end time and cause,
2. runs the same classifier and the same estimators as the real analysis,
3. compares the estimates with the planted values, over many repetitions.

It also runs the shortcut the method exists to avoid (dividing tokens still
alive by all tokens, ignoring that young tokens have not had time to end), to
show the size of the error it would make.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .lifecycle import (
    LP_ADD, LP_REMOVE, NEVER, PULLED, SILENT, SOLD, SWAP, UNOBSERVED,
    Event, Params, classify,
)
from .survival import HORIZONS, cumulative_incidence_exact, km_summary, logrank

DAY = 86_400.0
W = DAY
F = 5_000.0
PARAMS = Params(floor_usd=F, silence_s=W)


@dataclass(frozen=True)
class Truth:
    name: str
    p_never: float
    shape: float
    scale_days: float
    cause_mix: tuple[tuple[str, float], ...]

    def survival(self, t_days: float) -> float:
        return (1 - self.p_never) * math.exp(-((t_days / self.scale_days) ** self.shape))

    def incidence(self, cause: str, t_days: float) -> float:
        if cause == NEVER:
            return self.p_never
        share = dict(self.cause_mix).get(cause, 0.0)
        return (1 - self.p_never) * share * (1 - math.exp(-((t_days / self.scale_days) ** self.shape)))


TRUTHS = (
    Truth("pad_a", 0.85, 0.6, 4.0, ((SOLD, 0.55), (SILENT, 0.25), (PULLED, 0.15), (UNOBSERVED, 0.05))),
    Truth("pad_b", 0.70, 0.5, 10.0, ((SOLD, 0.40), (SILENT, 0.40), (PULLED, 0.10), (UNOBSERVED, 0.10))),
    # pad_c has exactly pad_a's truth: the log-rank test should not tell them apart.
    Truth("pad_c", 0.85, 0.6, 4.0, ((SOLD, 0.55), (SILENT, 0.25), (PULLED, 0.15), (UNOBSERVED, 0.05))),
)


def draw_truth(truth: Truth, n: int, rng: np.random.Generator, window_days: float):
    """Planted end time (seconds), cause, and follow-up to the cut-off (seconds)."""
    never = rng.random(n) < truth.p_never
    t_end = truth.scale_days * rng.weibull(truth.shape, n) * DAY
    t_end = np.maximum(np.round(t_end), 120.0)       # whole seconds, and after liquidity is in place
    t_end[never] = 0.0
    labels = [c for c, _ in truth.cause_mix]
    probs = np.array([p for _, p in truth.cause_mix])
    cause = rng.choice(labels, size=n, p=probs).astype(object)
    cause[never] = NEVER
    followup = np.round(rng.uniform(1.0, window_days * DAY, n))
    return t_end, cause, followup


def _keep_alive(rng, start: float, stop: float, level: float) -> tuple[list[Event], float]:
    """Small alternating trades, never more than 12 hours apart, from start to just before stop."""
    out, t, sign = [], start, 1
    while True:
        t += float(rng.integers(600, 12 * 3600))
        if t >= stop:
            break
        dq = 40.0 * sign
        level += dq
        out.append(Event(t, SWAP, dq, level))
        sign = -sign
    return out, level


def synth_history(t_end: float, cause: str, followup: float, rng) -> tuple[list[Event], bool]:
    """Event history from launch (t=0) to the snapshot for one token.

    Returns the events and whether withdrawals are observable for the token.
    """
    snapshot = followup + W
    observable = cause != UNOBSERVED
    ev: list[Event] = []

    if cause == NEVER:
        level = 0.0
        for k in range(int(rng.integers(1, 5))):
            dq = float(rng.uniform(50, 900))
            level += dq
            ev.append(Event(20.0 + 15 * k, SWAP, dq, level))
        if rng.random() < 0.7:
            t = min(snapshot - 1, 120.0 + float(rng.integers(0, 3600)))
            if t > ev[-1].t:
                ev.append(Event(t, SWAP, -level * 0.9, level * 0.1))
        return ev, observable

    start_level = float(rng.uniform(6_500, 60_000))
    ev.append(Event(30.0, LP_ADD if cause == PULLED else SWAP, start_level, start_level))
    level = start_level

    if t_end >= snapshot:                      # still going at the snapshot
        more, level = _keep_alive(rng, 30.0, snapshot, level)
        return ev + more, observable

    more, level = _keep_alive(rng, 30.0, t_end, level)
    ev += more
    below = float(rng.uniform(0, 4_000))
    if cause == SILENT:
        ev.append(Event(t_end, SWAP, 25.0, level + 25.0))          # the last trade; then nothing
        return ev, observable
    if cause == SOLD:
        ev.append(Event(t_end, SWAP, below - level, below))
    elif cause == PULLED:
        ev.append(Event(t_end, LP_REMOVE, below - level, below))
    else:                                       # reserves vanish with no visible withdrawal
        ev.append(Event(t_end, SWAP, -20.0, below))
    level = below
    t = t_end                                   # dust trading afterwards must not revive it
    for _ in range(int(rng.integers(0, 4))):
        t += float(rng.integers(600, 12 * 3600))
        if t >= snapshot:
            break
        ev.append(Event(t, SWAP, -1.0, max(0.0, level - 1.0)))
        level = max(0.0, level - 1.0)
    return ev, observable


def classify_cohort(t_end, cause, followup, rng):
    """Run every synthetic history through the real classifier."""
    n = len(t_end)
    duration = np.empty(n)
    ended = np.zeros(n, bool)
    cause_hat = np.empty(n, dtype=object)
    for i in range(n):
        events, observable = synth_history(float(t_end[i]), cause[i], float(followup[i]), rng)
        o = classify(0.0, events, followup[i] + W, PARAMS, lp_observable=observable)
        duration[i], ended[i], cause_hat[i] = o.duration_s, o.ended, o.cause
    return duration, ended, cause_hat


def planted_outcome(t_end, cause, followup):
    """What a perfect classifier must return for the planted truth."""
    ended = t_end <= followup
    duration = np.where(ended, t_end, followup)
    cause_expected = np.where(ended, cause, None)
    return duration, ended, cause_expected


def naive_share_alive(ended) -> float:
    """Shortcut 1: tokens not yet ended divided by all tokens, whatever their age."""
    return float(1.0 - np.mean(ended))


def naive_share_alive_old_enough(ended, followup_s, horizon_days: float = 30.0) -> float:
    """Shortcut 2: among tokens launched at least `horizon_days` ago, the share alive today.

    These tokens are older than the horizon, some much older, so this understates
    survival at the horizon itself.
    """
    old = followup_s >= horizon_days * DAY
    return float(1.0 - np.mean(ended[old])) if old.any() else float("nan")


def run_check(n_per_pad: int = 10_000, replications: int = 200, window_days: float = 60.0, seed: int = 20261210) -> dict:
    rng = np.random.default_rng(seed)
    acc = {t.name: {h: [] for h in HORIZONS} for t in TRUTHS}
    covered = {t.name: {h: 0 for h in HORIZONS} for t in TRUTHS}
    unobservable = {t.name: {h: 0 for h in HORIZONS} for t in TRUTHS}
    naive = {t.name: [] for t in TRUTHS}
    naive_old = {t.name: [] for t in TRUTHS}
    cif_acc = {t.name: {} for t in TRUTHS}
    mismatches = 0
    tokens = 0
    same_rejected = 0
    different_rejected = 0

    for _ in range(replications):
        rep = {}
        for truth in TRUTHS:
            t_end, cause, followup = draw_truth(truth, n_per_pad, rng, window_days)
            duration, ended, cause_hat = classify_cohort(t_end, cause, followup, rng)
            exp_dur, exp_ended, exp_cause = planted_outcome(t_end, cause, followup)
            mismatches += int(np.sum((ended != exp_ended) | (np.abs(duration - exp_dur) > 1e-6) | (cause_hat != exp_cause)))
            tokens += n_per_pad
            days = duration / DAY
            rep[truth.name] = (days, ended)
            s = km_summary(days, ended)
            for h in HORIZONS:
                row = s["horizons"][h]
                if not row["observable"]:      # nobody in this cohort was followed past the horizon
                    unobservable[truth.name][h] += 1
                    continue
                acc[truth.name][h].append(row["survival"])
                covered[truth.name][h] += int(row["ci_low"] <= truth.survival(h) <= row["ci_high"])
            naive[truth.name].append(naive_share_alive(ended))
            naive_old[truth.name].append(naive_share_alive_old_enough(ended, followup))
            cif = cumulative_incidence_exact(days, cause_hat)
            for k, by_h in cif.items():
                for h, v in by_h.items():
                    cif_acc[truth.name].setdefault(k, {}).setdefault(h, []).append(v)

        def p_overall(a, b):
            d = np.concatenate([rep[a][0], rep[b][0]])
            e = np.concatenate([rep[a][1], rep[b][1]])
            g = np.array([a] * n_per_pad + [b] * n_per_pad)
            return logrank(d, e, g)["overall_p"]

        same_rejected += int(p_overall("pad_a", "pad_c") < 0.05)
        different_rejected += int(p_overall("pad_a", "pad_b") < 0.05)

    report = {
        "seed": seed,
        "replications": replications,
        "tokens_per_launchpad": n_per_pad,
        "launch_window_days": window_days,
        "classifier": {"tokens": tokens, "mismatches": mismatches},
        "launchpads": {},
        "logrank": {
            "false_alarm_rate_when_identical": same_rejected / replications,
            "detection_rate_when_different": different_rejected / replications,
        },
    }
    for truth in TRUTHS:
        entry = {"survival": {}, "incidence": {}, "shortcuts": {
            "alive_today_over_all_tokens": float(np.mean(naive[truth.name])),
            "alive_today_among_tokens_30d_or_older": float(np.mean(naive_old[truth.name])),
            "planted_survival_30d": truth.survival(30.0),
        }}
        for h in HORIZONS:
            est = np.array(acc[truth.name][h])
            entry["survival"][f"{h:g}d"] = {
                "planted": truth.survival(h),
                "mean_estimate": float(est.mean()),
                "bias": float(est.mean() - truth.survival(h)),
                "sd_of_estimate": float(est.std(ddof=1)),
                "ci95_coverage": covered[truth.name][h] / len(est),
                "cohorts_estimated": int(len(est)),
                "cohorts_not_observable": unobservable[truth.name][h],
            }
        for k, by_h in sorted(cif_acc[truth.name].items()):
            entry["incidence"][k] = {
                f"{h:g}d": {"planted": truth.incidence(k, h), "mean_estimate": float(np.mean(v))}
                for h, v in sorted(by_h.items())
            }
        report["launchpads"][truth.name] = entry
    return report


def verdict(report: dict, tol_sd: float = 4.0) -> list[str]:
    """Reasons the check fails; an empty list means it passes.

    Pass conditions: the classifier reproduces every planted outcome; mean
    estimates sit within Monte Carlo error of the planted values; 95% intervals
    cover the truth about 95% of the time; identical launchpads are told apart
    no more often than the 5% the test allows.
    """
    problems = []
    r = report["replications"]
    if report["classifier"]["mismatches"]:
        problems.append(f"classifier disagreed with the planted outcome for {report['classifier']['mismatches']} tokens")
    for name, entry in report["launchpads"].items():
        for h, row in entry["survival"].items():
            if row["cohorts_not_observable"] > 0.02 * r:
                problems.append(f"{name} S({h}): not observable in {row['cohorts_not_observable']} of {r} cohorts")
            se = row["sd_of_estimate"] / math.sqrt(row["cohorts_estimated"])
            if abs(row["bias"]) > tol_sd * se + 1e-12:
                problems.append(f"{name} S({h}): bias {row['bias']:.2e} exceeds {tol_sd} standard errors ({se:.2e})")
            band = 3 * math.sqrt(0.95 * 0.05 / r)
            if not (0.95 - band - 0.01 <= row["ci95_coverage"] <= 1.0):
                problems.append(f"{name} S({h}): 95% interval covered the truth {row['ci95_coverage']:.1%} of the time")
        for k, by_h in entry["incidence"].items():
            for h, row in by_h.items():
                if abs(row["mean_estimate"] - row["planted"]) > 0.01:
                    problems.append(f"{name} incidence {k} at {h}: {row['mean_estimate']:.4f} vs planted {row['planted']:.4f}")
    band = 3 * math.sqrt(0.05 * 0.95 / r)
    if report["logrank"]["false_alarm_rate_when_identical"] > 0.05 + band:
        problems.append(f"log-rank false alarms {report['logrank']['false_alarm_rate_when_identical']:.1%} when launchpads are identical")
    if report["logrank"]["detection_rate_when_different"] < 0.9:
        problems.append(f"log-rank detected a real difference only {report['logrank']['detection_rate_when_different']:.1%} of the time")
    return problems
