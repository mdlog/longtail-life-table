"""One token's event history -> its outcome in every sensitivity cell."""

from __future__ import annotations

from typing import Sequence

from .analysis import grid
from .lifecycle import Event, Params, classify

DAY = 86_400.0


def outcome_rows(
    token: str,
    launchpad: str,
    t0: float,
    events: Sequence[Event],
    snapshot: float,
    *,
    weight: float = 1.0,
    lp_observable: bool = True,
    liq_at_launch: float = 0.0,
    cells: Sequence[tuple[float, int, bool]] | None = None,
) -> list[dict]:
    """One row per grid cell (or per cell in `cells`). A token launched after a cell's cut-off has no row in that cell."""
    rows = []
    for floor_usd, silence_h, anomalous in (cells if cells is not None else grid()):
        params = Params(floor_usd=floor_usd, silence_s=silence_h * 3600.0, include_anomalous=anomalous)
        o = classify(t0, events, snapshot, params, liq_at_launch=liq_at_launch, lp_observable=lp_observable)
        if o is None:
            continue
        cutoff = snapshot - params.silence_s
        rows.append(
            {
                "token": token,
                "launchpad": launchpad,
                "t0": float(t0),
                "weight": float(weight),
                "floor_usd": floor_usd,
                "silence_h": silence_h,
                "anomalous_included": anomalous,
                "ended": bool(o.ended),
                "duration_days": o.duration_s / DAY,
                "cause": o.cause,
                "revived": bool(o.revived),
                # Not the same as "not ended": no end is counted after the cut-off, so a token that fell below the
                # floor in the last window before the snapshot is censored, yet not alive at the snapshot.
                "alive_at_snapshot": bool(o.alive_at(snapshot - 1e-6)),
                "alive_at_7d": o.alive_at(t0 + 7 * DAY) if t0 + 7 * DAY <= cutoff else None,
                "alive_at_30d": o.alive_at(t0 + 30 * DAY) if t0 + 30 * DAY <= cutoff else None,
                "tie_break": bool(o.detail.get("tie_break", False)),
            }
        )
    return rows
