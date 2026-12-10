"""Check (e): a prediction committed before the outcome exists, scored afterwards.

On the first pipeline run the newest tokens (launched in the last few days) are
too young to have a 7-day outcome. For each of them the curve fitted on older
tokens gives a probability of still being alive at a fixed moment on 15
December. The file is committed that day; on 15 December the same tokens are
looked up and the prediction is scored.
"""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pandas as pd

from . import survival as sv

DAY = 86_400.0


TAIL_FIT_DAYS = 2.0


def _tail_hazard(times: np.ndarray, surv: np.ndarray, followed: float) -> float:
    """Daily hazard over the last `TAIL_FIT_DAYS` of follow-up, used past the end of the curve."""
    if followed < 2 * TAIL_FIT_DAYS:
        return 0.0
    a, b = _surv_at(times, surv, np.array([followed - TAIL_FIT_DAYS, followed]))
    return float(-np.log(b / a) / TAIL_FIT_DAYS) if a > 0 and b > 0 else 0.0


def _surv_at(times: np.ndarray, surv: np.ndarray, t: np.ndarray, followed: float | None = None, hazard: float = 0.0) -> np.ndarray:
    """S(t) from the Kaplan-Meier steps; past `followed` days, extended at a constant `hazard`."""
    pos = np.searchsorted(times, t, side="right") - 1
    out = np.where(pos >= 0, surv[np.clip(pos, 0, None)], 1.0)
    if followed is not None and hazard > 0:
        end = surv[np.clip(np.searchsorted(times, followed, side="right") - 1, 0, None)] if len(times) else 1.0
        out = np.where(t > followed, end * np.exp(-hazard * (t - followed)), out)
    return out


def make_prediction(head: pd.DataFrame, snapshot: float, target: float, newest_days: float = 3.0) -> dict:
    """`head`: headline-cell token rows. Tokens launched in the last `newest_days` are predicted from the older ones."""
    cutoff = snapshot - DAY
    young = head["t0"] >= snapshot - newest_days * DAY
    out = {
        "snapshot": snapshot, "target": target, "newest_days": newest_days, "launchpads": {}, "tokens": {},
        "method": "Kaplan-Meier on the older tokens of the same launchpad; P(alive at target | alive at the cut-off) = S(age at target) / S(age at cut-off); "
                  f"past the older tokens' longest follow-up, S is extended at the constant hazard of its last {TAIL_FIT_DAYS:g} days.",
    }
    for pad, g in head.groupby("launchpad"):
        old, new = g[~young.loc[g.index]], g[young.loc[g.index]]
        if len(old) < 200 or new.empty:
            continue
        curve = sv.km_curve(old["duration_days"], old["ended"], None)
        times, surv = curve["t"].to_numpy(), curve["survival"].to_numpy()
        # Past the longest follow-up of the older tokens the curve has no steps; holding it flat would
        # assume no token dies after that age. It is extended at the hazard of its last two days instead.
        followed = float(old["duration_days"].max())
        hazard = _tail_hazard(times, surv, followed)
        age_now = (cutoff - new["t0"].to_numpy()) / DAY
        age_then = (target - new["t0"].to_numpy()) / DAY
        # Already ended: predicted not alive. Still alive at age a: S(age at target) / S(a).
        s_now, s_then = _surv_at(times, surv, age_now, followed, hazard), _surv_at(times, surv, age_then, followed, hazard)
        p = np.where(new["ended"].to_numpy(), 0.0, np.divide(s_then, s_now, out=np.zeros_like(s_then), where=s_now > 0))
        expected = float(p.sum())
        sd = float(np.sqrt((p * (1 - p)).sum()))
        out["launchpads"][pad] = {
            "tokens": int(len(new)),
            "fitted_on": int(len(old)),
            "alive_at_snapshot": int((~new["ended"]).sum()),
            "predicted_alive": expected,
            "predicted_share": expected / len(new),
            "interval90_alive": [max(0.0, expected - 1.645 * sd), expected + 1.645 * sd],
            "curve_followed_days": followed,
            "tail_hazard_per_day": hazard,
            "ages_at_target_beyond_the_curve": int((age_then > followed).sum()),
        }
        out["tokens"].update({tok: round(float(x), 6) for tok, x in zip(new["token"], p)})
    body = json.dumps(out, sort_keys=True)
    out["sha256"] = hashlib.sha256(body.encode()).hexdigest()
    return out


def score(prediction: dict, alive_at_target: dict[str, bool]) -> dict:
    """Compare with what happened. `alive_at_target`: token -> alive at the target moment."""
    probs = prediction["tokens"]
    common = sorted(set(probs) & set(alive_at_target))
    p = np.array([probs[t] for t in common])
    y = np.array([1.0 if alive_at_target[t] else 0.0 for t in common])
    base = float(y.mean()) if len(y) else 0.0
    return {
        "tokens_scored": len(common),
        "tokens_missing": len(probs) - len(common),
        "predicted_alive": float(p.sum()),
        "actual_alive": int(y.sum()),
        "brier": float(np.mean((p - y) ** 2)) if len(y) else None,
        "brier_of_always_predicting_the_actual_share": float(np.mean((base - y) ** 2)) if len(y) else None,
    }
