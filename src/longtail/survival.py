"""Estimators named in METHODS.md.

* Kaplan-Meier with right-censoring, 95% intervals on the log-log scale
  (lifelines `KaplanMeierFitter`).
* Log-rank across groups and pairwise with Holm correction (lifelines).
* Cumulative incidence by cause, Aalen-Johansen (lifelines
  `AalenJohansenFitter`), with an independent closed-form implementation used
  to cross-check it.
* Bootstrap intervals for the headline numbers.

Durations are in days. An event at duration 0 is a token that never reached
the liquidity floor.
"""

from __future__ import annotations

import warnings
from itertools import combinations

import numpy as np
import pandas as pd
from lifelines import AalenJohansenFitter, KaplanMeierFitter
from lifelines.statistics import logrank_test, multivariate_logrank_test

HORIZONS = (7.0, 30.0)
_TIE_EPS = 1e-9  # days; far below the one-second resolution of the data (1.2e-5 days)


def _step_at(series: pd.Series, t: float) -> float:
    """Value of a right-continuous step function at t."""
    idx = series.index.values
    pos = np.searchsorted(idx, t, side="right") - 1
    return float(series.iloc[pos]) if pos >= 0 else float("nan")


def km_fit(durations, ended, weights=None, label: str = "") -> KaplanMeierFitter:
    kmf = KaplanMeierFitter(label=label or "km")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # lifelines warns about non-integer weights; they are sampling weights
        kmf.fit(np.asarray(durations, float), np.asarray(ended, bool), weights=weights)
    return kmf


def km_interval(kmf: KaplanMeierFitter) -> pd.DataFrame:
    """95% interval of a fitted Kaplan-Meier curve on the log-log scale, Greenwood's variance.

    The variance is summed over the weighted counts as they are: d / (n (n - d))
    at each time, with n the weighted number at risk and d the weighted number
    ended. lifelines computes the same sum after cutting n down to a whole
    number, which leaves unweighted data untouched and widens the interval when
    the weights are sampling weights (METHODS amendment 12; found by
    recomputing in R, whose survfit this now matches to nine decimals).
    """
    table = kmf.event_table
    n, d = table["at_risk"].to_numpy(float), table["observed"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        terms = d / (n * (n - d))
    terms[~np.isfinite(terms)] = 0.0                      # the curve has reached zero: nothing left to add
    var = pd.Series(np.cumsum(terms), index=table.index).reindex(kmf.timeline, method="pad").fillna(0.0).to_numpy()
    s = kmf.survival_function_.iloc[:, 0].to_numpy(float)
    z = 1.959963984540054
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        v = np.log(s)
        lo = np.exp(-np.exp(np.log(-v) - z * np.sqrt(var) / v))
        hi = np.exp(-np.exp(np.log(-v) + z * np.sqrt(var) / v))
    out = pd.DataFrame({"ci_low": lo, "ci_high": hi}, index=kmf.survival_function_.index)
    return out.fillna(1.0)                                # before the first end the curve is 1 and so is its interval, as in lifelines


def effective_weights(weights):
    """Sampling weights scaled to sum to the Kish effective sample size, (sum w)^2 / sum w^2.

    lifelines reads weights as counts: weights summing to the number of launches
    they stand for make intervals and tests as sure as if every launch had been
    pulled. Scaled like this, point estimates are unchanged and the variances
    are those of the tokens actually sampled (METHODS amendment 10).
    """
    if weights is None:
        return None
    w = np.asarray(weights, float)
    if not w.size or w.sum() <= 0:
        return w
    return w * (w.sum() / float((w ** 2).sum()))


def zero_upper_bound(m: float) -> float:
    """Exact (Clopper-Pearson) 95% upper bound on a share when 0 of m are alive."""
    return float(1.0 - 0.025 ** (1.0 / m)) if m >= 1 else 1.0


def all_ended(durations, ended) -> bool:
    """True when the Kaplan-Meier curve reaches zero: every token at the longest duration ended there."""
    durations = np.asarray(durations, float)
    ended = np.asarray(ended, bool)
    return bool(len(durations)) and bool(ended[durations == durations.max()].all())


def km_summary(durations, ended, weights=None, horizons=HORIZONS, followed=None) -> dict:
    """Survival at each horizon with its 95% interval and the number still at risk.

    A horizon beyond the longest follow-up in the group is reported as not
    observable, never extrapolated. The one exception (METHODS amendment 10):
    when every token of the group has ended, the curve is zero from the last end
    on, and a horizon that some tokens could have been followed to is read as
    zero. `followed[h]` gives the effective number of tokens launched at least
    h before the cut-off; the upper bound is the exact one for 0 alive of them.
    """
    durations = np.asarray(durations, float)
    ended = np.asarray(ended, bool)
    kmf = km_fit(durations, ended, weights)
    sf = kmf.survival_function_.iloc[:, 0]
    ci = km_interval(kmf)
    out = {"n": int(len(durations)), "events": int(ended.sum()), "max_followup_days": float(durations.max()), "horizons": {}}
    zero = all_ended(durations, ended)
    for h in horizons:
        if durations.max() < h:
            m = (followed or {}).get(h, 0.0)
            if zero and m >= 1:
                out["horizons"][h] = {
                    "observable": True, "survival": 0.0, "ci_low": 0.0, "ci_high": zero_upper_bound(m),
                    "at_risk": 0, "every_token_ended_before": True, "followed_to_horizon": float(m),
                }
            else:
                out["horizons"][h] = {"observable": False}
            continue
        out["horizons"][h] = {
            "observable": True,
            "survival": _step_at(sf, h),
            "ci_low": _step_at(ci.iloc[:, 0], h),
            "ci_high": _step_at(ci.iloc[:, 1], h),
            "at_risk": int((durations > h).sum()),
        }
    return out


def km_curve(durations, ended, weights=None) -> pd.DataFrame:
    """Full curve for plotting: time, survival, interval."""
    kmf = km_fit(durations, ended, weights)
    ci = km_interval(kmf)
    return pd.DataFrame(
        {
            "t": kmf.survival_function_.index.values,
            "survival": kmf.survival_function_.iloc[:, 0].values,
            "ci_low": ci.iloc[:, 0].values,
            "ci_high": ci.iloc[:, 1].values,
        }
    )


def holm(pvalues: dict) -> dict:
    """Holm step-down adjusted p-values."""
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(items)
    adjusted, running = {}, 0.0
    for rank, (k, p) in enumerate(items):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[k] = running
    return adjusted


def logrank(durations, ended, groups, weights=None) -> dict:
    """Overall log-rank test across groups, then pairwise with Holm correction."""
    durations = np.asarray(durations, float)
    ended = np.asarray(ended, bool)
    groups = np.asarray(groups)
    names = sorted(set(groups.tolist()))
    if weights is not None:
        # each group's weights scaled to its own effective sample size (METHODS amendment 10)
        weights = np.asarray(weights, float).copy()
        for g in names:
            weights[groups == g] = effective_weights(weights[groups == g])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        overall = multivariate_logrank_test(durations, groups, ended, weights=weights)
        raw = {}
        for a, b in combinations(names, 2):
            ma, mb = groups == a, groups == b
            r = logrank_test(
                durations[ma], durations[mb], ended[ma], ended[mb],
                weights_A=None if weights is None else np.asarray(weights)[ma],
                weights_B=None if weights is None else np.asarray(weights)[mb],
            )
            raw[(a, b)] = float(r.p_value)
    adj = holm(raw) if raw else {}
    return {
        "groups": names,
        "overall_statistic": float(overall.test_statistic),
        "overall_p": float(overall.p_value),
        "pairwise": [
            {"a": a, "b": b, "p_raw": raw[(a, b)], "p_holm": adj[(a, b)]} for (a, b) in raw
        ],
    }


def cumulative_incidence_exact(durations, causes, horizons=HORIZONS, weights=None) -> dict:
    """Aalen-Johansen cumulative incidence in closed form.

    `causes` holds a cause label for ended tokens and None for censored ones.
    At each distinct time: increment for cause k = S(t-) * d_k / n, where S is
    overall survival from all causes. Ties are handled exactly.
    """
    durations = np.asarray(durations, float)
    causes = np.asarray([c if c is not None else "" for c in causes], dtype=object)
    w = np.ones(len(durations)) if weights is None else np.asarray(weights, float)
    labels = sorted(c for c in set(causes.tolist()) if c)
    times, inv = np.unique(durations, return_inverse=True)
    leaving = np.bincount(inv, weights=w, minlength=len(times))
    at_risk = w.sum() - np.concatenate([[0.0], np.cumsum(leaving)[:-1]])
    d_all = np.bincount(inv, weights=w * (causes != ""), minlength=len(times))
    surv_after = np.cumprod(1.0 - np.divide(d_all, at_risk, out=np.zeros_like(d_all), where=at_risk > 0))
    surv_before = np.concatenate([[1.0], surv_after[:-1]])
    out = {}
    for k in labels:
        d_k = np.bincount(inv, weights=w * (causes == k), minlength=len(times))
        cif = np.cumsum(surv_before * np.divide(d_k, at_risk, out=np.zeros_like(d_k), where=at_risk > 0))
        out[k] = {}
        for h in horizons:
            pos = np.searchsorted(times, h, side="right") - 1
            # past the last time it is known only if the curve reached zero there (every token ended)
            known = durations.max() >= h or surv_after[-1] <= 1e-12
            out[k][h] = float(cif[pos]) if pos >= 0 and known else (0.0 if pos < 0 else float("nan"))
    return out


def cumulative_incidence(durations, causes, horizons=HORIZONS, weights=None, with_intervals: bool = True, observable=None) -> dict:
    """Cumulative incidence by cause from lifelines' Aalen-Johansen fitter.

    lifelines cannot take two different causes at exactly the same time and
    would otherwise jitter them at random. Ties between causes are broken here
    deterministically by a shift of a billionth of a day per cause, so results
    are reproducible to the last digit.
    """
    durations = np.asarray(durations, float)
    labels = sorted({c for c in causes if c is not None})
    code = {c: i + 1 for i, c in enumerate(labels)}
    events = np.array([code[c] if c is not None else 0 for c in causes], dtype=int)
    shifted = durations + events * _TIE_EPS
    out = {}
    for k in labels:
        ajf = AalenJohansenFitter(calculate_variance=with_intervals)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ajf.fit(shifted, events, event_of_interest=code[k], weights=weights)
        cif = ajf.cumulative_density_.iloc[:, 0]
        out[k] = {}
        for h in horizons:
            if durations.max() < h and not (observable or {}).get(h):
                out[k][h] = {"observable": False}
                continue
            row = {"observable": True, "incidence": _step_at(cif, h + len(labels) * _TIE_EPS)}
            if with_intervals:
                ci = ajf.confidence_interval_
                row["ci_low"] = _step_at(ci.iloc[:, 0], h + len(labels) * _TIE_EPS)
                row["ci_high"] = _step_at(ci.iloc[:, 1], h + len(labels) * _TIE_EPS)
            out[k][h] = row
    return out


def km_at(durations, ended, horizons=HORIZONS, weights=None) -> np.ndarray:
    """Kaplan-Meier survival at the horizons, in plain numpy (used by the bootstrap)."""
    durations = np.asarray(durations, float)
    ended = np.asarray(ended, bool)
    w = np.ones(len(durations)) if weights is None else np.asarray(weights, float)
    times, inv = np.unique(durations, return_inverse=True)
    leaving = np.bincount(inv, weights=w, minlength=len(times))
    at_risk = w.sum() - np.concatenate([[0.0], np.cumsum(leaving)[:-1]])
    d = np.bincount(inv, weights=w * ended, minlength=len(times))
    surv = np.cumprod(1.0 - np.divide(d, at_risk, out=np.zeros_like(d), where=at_risk > 0))
    out = np.empty(len(horizons))
    for i, h in enumerate(horizons):
        pos = np.searchsorted(times, h, side="right") - 1
        out[i] = surv[pos] if pos >= 0 else 1.0
    return out


def bootstrap_km(durations, ended, horizons=HORIZONS, n_boot: int = 2000, seed: int = 20261210, weights=None) -> dict:
    """Percentile intervals from resampling tokens with replacement.

    `weights` are sampling weights; a resample multiplies them by how many
    times each token was drawn.
    """
    durations = np.asarray(durations, float)
    ended = np.asarray(ended, bool)
    base = np.ones(len(durations)) if weights is None else np.asarray(weights, float)
    rng = np.random.default_rng(seed)
    n = len(durations)
    draws = np.empty((n_boot, len(horizons)))
    for b in range(n_boot):
        counts = rng.multinomial(n, np.full(n, 1.0 / n))
        draws[b] = km_at(durations, ended, horizons, weights=counts * base)
    lo, hi = np.percentile(draws, [2.5, 97.5], axis=0)
    return {h: {"ci_low": float(lo[i]), "ci_high": float(hi[i])} for i, h in enumerate(horizons)}
