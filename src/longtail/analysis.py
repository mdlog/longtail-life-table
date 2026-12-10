"""From the token outcome table to every published number.

Input: one row per token per sensitivity cell, with columns

    token, launchpad, t0, weight, floor_usd, silence_h, anomalous_included,
    ended, duration_days, cause, revived, alive_at_7d, alive_at_30d

Output: one JSON-serialisable dict. Nothing else feeds the page, so rebuilding
this dict from the frozen raw snapshot and comparing it with the committed copy
checks every figure at once.

The rules applied here are the ones fixed in METHODS.md before any data was
pulled: Kaplan-Meier per launchpad with log-log intervals, log-rank overall and
pairwise with Holm, Aalen-Johansen cumulative incidence by cause, bootstrap
intervals for the headline numbers, launchpads under 200 tokens pooled as
"other", and the "no difference" rule.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import survival as sv
from .lifecycle import CAUSES

GRID_F = (5_000.0, 1_000.0, 10_000.0, 50_000.0)
GRID_W_H = (24, 72, 168)
GRID_ANOM = (False, True)
HEADLINE = (5_000.0, 24, False)
MIN_TOKENS = 200
ALPHA = 0.05
HORIZONS = (7.0, 30.0)
AT_RISK_DAYS = (0, 1, 3, 7, 14, 30)
OTHER = "other"


def cell_key(floor_usd: float, silence_h: int, anomalous_included: bool) -> str:
    return f"F{int(floor_usd)}_W{int(silence_h)}h_{'incl' if anomalous_included else 'excl'}"


def grid() -> list[tuple[float, int, bool]]:
    return [(f, w, a) for f in GRID_F for w in GRID_W_H for a in GRID_ANOM]


def assign_groups(launchpads: pd.Series, min_tokens: int = MIN_TOKENS) -> tuple[pd.Series, list[str]]:
    """Launchpads with fewer than `min_tokens` tokens are pooled as "other"."""
    counts = launchpads.value_counts()
    small = sorted(counts[counts < min_tokens].index.tolist())
    return launchpads.where(~launchpads.isin(small), OTHER), small


def _curve_points(d, e, w, n_points: int = 160) -> list[list[float]]:
    """The Kaplan-Meier curve read off at fixed ages (log-spaced from one minute), for plotting."""
    curve = sv.km_curve(d, e, w)
    t = curve["t"].values
    tmax = float(np.max(d))
    ages = np.unique(np.concatenate([[0.0], np.geomspace(1 / 1440, max(tmax, 2 / 1440), n_points), [7.0, 30.0]]))
    ages = ages[ages <= tmax]
    pos = np.searchsorted(t, ages, side="right") - 1
    return [
        [float(a), float(curve["survival"].values[p]), float(curve["ci_low"].values[p]), float(curve["ci_high"].values[p])]
        for a, p in zip(ages, pos)
        if p >= 0
    ]


def _group_block(g: pd.DataFrame, *, full: bool, n_boot: int) -> dict:
    d = g["duration_days"].to_numpy(float)
    e = g["ended"].to_numpy(bool)
    w = g["weight"].to_numpy(float)
    weights = None if np.allclose(w, w[0]) else sv.effective_weights(w)
    causes = [c if en else None for c, en in zip(g["cause"], e)]
    # how many tokens (an effective number, under their weights) could have been followed to each horizon
    followed = {}
    for h in HORIZONS:
        col = f"alive_at_{int(h)}d"
        if col in g:
            reach = g[col].notna().to_numpy()
            followed[h] = 0.0 if not reach.any() else float(reach.sum()) if weights is None else float(sv.effective_weights(w[reach]).sum())
    km = sv.km_summary(d, e, weights, HORIZONS, followed=followed)
    exact = sv.cumulative_incidence_exact(d, causes, HORIZONS, weights)
    block = {
        "n": int(len(g)),
        "ended": int(e.sum()),
        "censored": int((~e).sum()),
        "weighted": weights is not None,
        "max_followup_days": km["max_followup_days"],
        "survival": {str(int(h)): km["horizons"][h] for h in HORIZONS},
        "ended_by_cause_count": {c: int(sum(1 for x in causes if x == c)) for c in CAUSES},
        "incidence_exact": {
            c: {str(int(h)): (exact.get(c, {}).get(h, 0.0) if km["horizons"][h]["observable"] else None) for h in HORIZONS}
            for c in CAUSES
        },
    }
    if not full:
        return block
    boot = sv.bootstrap_km(d, e, HORIZONS, n_boot=n_boot, weights=weights)
    for h in HORIZONS:
        s = km["horizons"][h]
        if s["observable"]:
            # every resample of a curve that reached zero is zero: the exact bound is the honest interval
            block["survival"][str(int(h))]["bootstrap"] = {"ci_low": 0.0, "ci_high": s["ci_high"]} if s.get("every_token_ended_before") else boot[h]
    lifelines_cif = sv.cumulative_incidence(d, causes, HORIZONS, weights, observable={h: km["horizons"][h]["observable"] for h in HORIZONS})
    block["incidence"] = {
        c: {str(int(h)): lifelines_cif.get(c, {}).get(h, {"observable": km["horizons"][h]["observable"], "incidence": 0.0}) for h in HORIZONS}
        for c in CAUSES
    }
    block["at_risk"] = {str(a): int((d > a).sum()) if a else int(len(d)) for a in AT_RISK_DAYS}
    block["curve"] = _curve_points(d, e, weights)
    # "Still alive at t" and "will be alive again later" differ for tokens that dropped out and came back.
    block["revived_share"] = float(g["revived"].mean())
    if "tie_break" in g:
        # ended tokens whose cause was decided by the larger share because neither exceeded half
        block["cause_decided_by_larger_share"] = int((g["tie_break"] & g["ended"]).sum())
    for h, col in ((7, "alive_at_7d"), (30, "alive_at_30d")):
        counted = g[(g["duration_days"] > h)]
        known = counted[counted[col].notna()]
        block[f"counted_alive_at_{h}d_but_not_alive_that_day"] = {
            "counted": int(len(counted)),
            "not_alive_that_day": int((known[col] == False).sum()),  # noqa: E712
        }
    return block


def analyse_cell(df: pd.DataFrame, groups: pd.Series, *, full: bool = False, n_boot: int = 2000) -> dict:
    df = df.assign(group=groups.reindex(df.index).values)
    names = sorted(df["group"].unique(), key=lambda x: (x == OTHER, x))
    out = {"launchpads": {name: _group_block(df[df["group"] == name], full=full, n_boot=n_boot) for name in names}}
    block = _group_block(df, full=full, n_boot=n_boot)
    out["all"] = block
    named = [n for n in names if n != OTHER]
    if len(named) >= 2:
        sub = df[df["group"].isin(named)]
        w = sub["weight"].to_numpy(float)
        same = all(np.allclose(x, x[0]) for x in (sub.loc[sub["group"] == n, "weight"].to_numpy(float) for n in named))
        out["logrank"] = sv.logrank(sub["duration_days"], sub["ended"], sub["group"], None if same else w)
    else:
        out["logrank"] = None
    for h in HORIZONS:
        key = str(int(h))
        seen = [(n, out["launchpads"][n]["survival"][key]) for n in named]
        seen = [(n, s["survival"]) for n, s in seen if s.get("observable")]
        out[f"ordering_{key}d"] = [n for n, _ in sorted(seen, key=lambda kv: (-kv[1], kv[0]))]
    return out


def conclusion(cells: dict, headline_key: str) -> dict:
    """The rule fixed in advance for when the launchpads may be said to differ.

    The order of the launchpads is read at 30 days where at least two of them
    were followed that long in the headline cell, and at 7 days otherwise
    (METHODS amendment 5).
    """
    head = cells[headline_key]
    if head["logrank"] is None:
        return {"separates": None, "reason": "fewer than two launchpads have at least 200 tokens", "cells_checked": len(cells)}
    horizon = 30 if len(head["ordering_30d"]) >= 2 else 7
    order_key = f"ordering_{horizon}d"
    significant = head["logrank"]["overall_p"] < ALPHA
    base = head[order_key]
    flips = [k for k, c in cells.items() if c[order_key] != base]
    not_significant_in = [k for k, c in cells.items() if c["logrank"] and not c["logrank"]["overall_p"] < ALPHA]
    pairs = []
    for p in head["logrank"]["pairwise"]:
        a, b = p["a"], p["b"]
        orders = set()
        for c in cells.values():
            o = c[order_key]
            if a in o and b in o:
                orders.add(o.index(a) < o.index(b))
        sig = p["p_holm"] < ALPHA
        pairs.append({"a": a, "b": b, "p_holm": p["p_holm"], "significant": sig, "same_order_in_every_cell": len(orders) == 1, "separated": bool(sig and len(orders) == 1)})
    return {
        # The rule as first written: all launchpads at once (kept for the record).
        "separates": bool(significant and not flips),
        # The rule as applied (METHODS amendment 3, made before outcome data): pair by pair.
        "separated_pairs": [[p["a"], p["b"]] for p in pairs if p["separated"]],
        "headline_logrank_p": head["logrank"]["overall_p"],
        "headline_significant": bool(significant),
        "ordering_horizon_days": horizon,
        "ordering_headline": base,
        "ordering_30d_headline": head["ordering_30d"],
        "cells_checked": len(cells),
        "cells_where_ordering_differs": flips,
        "cells_where_30d_ordering_differs": [k for k, c in cells.items() if c["ordering_30d"] != head["ordering_30d"]],
        "cells_where_logrank_not_significant": not_significant_in,
        "pairs": pairs,
    }


def round_floats(obj, digits: int = 6):
    """Published numbers are fixed to six decimals so a rebuild can be compared exactly."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return round(obj, digits)
    if isinstance(obj, (np.floating,)):
        return round_floats(float(obj), digits)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, dict):
        return {str(k): round_floats(v, digits) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [round_floats(v, digits) for v in obj]
    return obj


def analyse(tokens: pd.DataFrame, meta: dict, n_boot: int = 2000) -> dict:
    """Every published number, for the headline cell in full and for each grid cell in brief."""
    # A fixed row order: the bootstrap resamples by position, so the result must not depend on input order.
    tokens = tokens.sort_values(["token", "floor_usd", "silence_h", "anomalous_included"], kind="mergesort").reset_index(drop=True)
    keys = [cell_key(f, w, a) for f, w, a in zip(tokens["floor_usd"], tokens["silence_h"], tokens["anomalous_included"])]
    tokens = tokens.assign(cell=keys)
    headline_key = cell_key(*HEADLINE)
    head = tokens[tokens["cell"] == headline_key]
    if head.empty:
        raise ValueError("the headline cell is missing from the token table")
    group_of, pooled = assign_groups(head.set_index("token")["launchpad"])
    cells = {}
    for key, df in tokens.groupby("cell", sort=True):
        groups = pd.Series(group_of.reindex(df["token"]).values, index=df.index)
        cells[key] = analyse_cell(df, groups, full=(key == headline_key), n_boot=n_boot)
        f, w, a = df["floor_usd"].iloc[0], df["silence_h"].iloc[0], df["anomalous_included"].iloc[0]
        cells[key]["settings"] = {"floor_usd": float(f), "silence_h": int(w), "anomalous_included": bool(a)}
    t0 = head["t0"].to_numpy(float)
    result = {
        "meta": {
            **meta,
            "tokens": int(len(head)),
            "launch_window_utc": [float(t0.min()), float(t0.max())],
            "launchpads_by_tokens": {k: int(v) for k, v in head["launchpad"].value_counts().items()},
            "pooled_as_other": pooled,
            "min_tokens_for_own_curve": MIN_TOKENS,
            "attribution": "Data by CoinGecko API",
        },
        "headline_cell": headline_key,
        "cells": cells,
        "conclusion": conclusion(cells, headline_key),
    }
    return round_floats(result)
