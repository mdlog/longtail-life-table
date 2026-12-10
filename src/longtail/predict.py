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


def _surv_at(times: np.ndarray, surv: np.ndarray, t: np.ndarray) -> np.ndarray:
    pos = np.searchsorted(times, t, side="right") - 1
    return np.where(pos >= 0, surv[np.clip(pos, 0, None)], 1.0)


def make_prediction(head: pd.DataFrame, snapshot: float, target: float, newest_days: float = 3.0) -> dict:
    """`head`: headline-cell token rows. Tokens launched in the last `newest_days` are predicted from the older ones."""
    cutoff = snapshot - DAY
    young = head["t0"] >= snapshot - newest_days * DAY
    out = {"snapshot": snapshot, "target": target, "newest_days": newest_days, "launchpads": {}, "tokens": {}}
    for pad, g in head.groupby("launchpad"):
        old, new = g[~young.loc[g.index]], g[young.loc[g.index]]
        if len(old) < 200 or new.empty:
            continue
        curve = sv.km_curve(old["duration_days"], old["ended"], None)
        times, surv = curve["t"].to_numpy(), curve["survival"].to_numpy()
        age_now = (cutoff - new["t0"].to_numpy()) / DAY
        age_then = (target - new["t0"].to_numpy()) / DAY
        # Already ended: predicted not alive. Still alive at age a: S(age at target) / S(a).
        s_now, s_then = _surv_at(times, surv, age_now), _surv_at(times, surv, age_then)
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
