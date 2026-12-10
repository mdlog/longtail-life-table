"""Turn one token's event history into an outcome, exactly as METHODS.md defines it.

Input is source-agnostic: a time-ordered list of events for the token across
all of its pools, each carrying the token's real liquidity right after it.
Adapters build that list from API rows; this module only applies the
definitions, so it can be tested on hand-made histories with known answers.

Definitions implemented here (see METHODS.md):

* alive at t   : L(t) >= F and a qualifying trade in (t - W, t]; the launch
                 counts as a trade for the first W.
* ended        : not alive at the snapshot C and never alive again before it.
* end time T   : last moment alive; for "trading stopped", the last trade.
* cut-off      : C* = C - W. Ends after C* are not counted; the token is
                 censored at C* instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

SWAP, LP_ADD, LP_REMOVE = 0, 1, 2

NEVER = "never_reached_floor"
PULLED = "liquidity_pulled"
SOLD = "sold_down"
UNOBSERVED = "liquidity_gone_unobserved"
SILENT = "trading_stopped"
CAUSES = (NEVER, PULLED, SOLD, UNOBSERVED, SILENT)


@dataclass(frozen=True)
class Event:
    t: float            # epoch seconds
    kind: int           # SWAP, LP_ADD or LP_REMOVE
    dq_usd: float       # signed change in quote reserves caused by this event, in USD
    liq_after: float    # token's real liquidity (USD) right after this event
    anomalous: bool = False


@dataclass(frozen=True)
class Params:
    floor_usd: float = 5_000.0
    silence_s: float = 86_400.0
    include_anomalous: bool = False
    attribution_window_s: float = 86_400.0


@dataclass
class Outcome:
    ended: bool                 # True: an end was observed. False: right-censored.
    duration_s: float           # launch to end, or launch to the cut-off
    cause: str | None           # one of CAUSES when ended
    end_time: float | None
    alive_intervals: list[tuple[float, float]] = field(default_factory=list)
    revived: bool = False       # dropped out of "alive" and came back at least once
    detail: dict = field(default_factory=dict)

    def alive_at(self, t: float) -> bool:
        return any(a <= t < b for a, b in self.alive_intervals)


def classify(
    t0: float,
    events: Sequence[Event],
    snapshot: float,
    params: Params = Params(),
    *,
    liq_at_launch: float = 0.0,
    lp_observable: bool = True,
) -> Outcome | None:
    """Outcome for one token, or None if it launched after the cut-off.

    `events` must be sorted by time and lie in [t0, snapshot].
    `lp_observable` says whether liquidity-provider withdrawals would show up in
    `events` for this token's pools; when they would not, a fall that swaps do
    not explain is reported as unobserved, not guessed.
    """
    F, W = params.floor_usd, params.silence_s
    cutoff = snapshot - W
    if cutoff <= t0:
        return None

    def qualifies(e: Event) -> bool:
        return e.kind == SWAP and (params.include_anomalous or not e.anomalous)

    # Sweep the timeline segment by segment. Within a segment liquidity is
    # constant, so "alive" can only lapse by silence (W after the last trade).
    intervals: list[tuple[float, float]] = []
    lapse: dict | None = None            # how the most recent alive spell ended
    level = liq_at_launch
    last_q = t0                          # launch counts as a trade
    seg_start = t0
    n = len(events)
    for i in range(n + 1):
        seg_end = events[i].t if i < n else snapshot
        if seg_end > seg_start or i == n:
            if level >= F and last_q + W > seg_start:
                end = min(seg_end, last_q + W)
                if end > seg_start:
                    if intervals and intervals[-1][1] == seg_start:
                        intervals[-1] = (intervals[-1][0], end)
                    else:
                        intervals.append((seg_start, end))
                if end < seg_end or (i == n and last_q + W <= snapshot):
                    lapse = {"reason": "silence", "at": end, "last_trade": last_q}
                elif i < n:
                    lapse = {"reason": "event", "at": end, "index": i}
        if i < n:
            e = events[i]
            level = e.liq_after
            if qualifies(e):
                last_q = e.t
            seg_start = e.t

    alive_at_snapshot = level >= F and last_q + W > snapshot
    revived = len(intervals) > 1
    censored = Outcome(False, cutoff - t0, None, None, intervals, revived)

    if alive_at_snapshot:
        return censored
    if not intervals:
        return Outcome(True, 0.0, NEVER, t0, intervals, False, {"peak_liquidity": _peak(events, liq_at_launch)})

    assert lapse is not None
    if lapse["reason"] == "silence":
        T = lapse["last_trade"]
        if T > cutoff:
            return censored
        return Outcome(True, T - t0, SILENT, T, intervals, revived, {"liquidity_at_end": _level_at(events, T, liq_at_launch)})

    # The spell ended at an event. If that event still left liquidity at or above
    # the floor, the lapse was silence that happened to coincide with it.
    j = lapse["index"]
    T = events[j].t
    if events[j].liq_after >= F:
        T = _last_qualifying_before(events, j, t0, qualifies)
        if T > cutoff:
            return censored
        return Outcome(True, T - t0, SILENT, T, intervals, revived, {"liquidity_at_end": _level_at(events, T, liq_at_launch)})
    if T > cutoff:
        return censored
    cause, detail = _attribute(events, j, t0, liq_at_launch, params.attribution_window_s, lp_observable)
    return Outcome(True, T - t0, cause, T, intervals, revived, detail)


def _peak(events: Sequence[Event], liq_at_launch: float) -> float:
    return max([liq_at_launch] + [e.liq_after for e in events])


def _level_at(events: Sequence[Event], t: float, liq_at_launch: float) -> float:
    level = liq_at_launch
    for e in events:
        if e.t > t:
            break
        level = e.liq_after
    return level


def _last_qualifying_before(events, j, t0, qualifies) -> float:
    for k in range(j - 1, -1, -1):
        if qualifies(events[k]):
            return events[k].t
    return t0


def _attribute(events, j, t0, liq_at_launch, window_s, lp_observable) -> tuple[str, dict]:
    """Which mechanism took liquidity below the floor for the last time.

    The fall is measured from the highest level reached in the window before
    the end (24 h, or since launch) down to the level right after the end.
    Withdrawals and net selling are summed over that same stretch.
    """
    T = events[j].t
    start = max(t0, T - window_s)
    # Level in force at the window start, then every level set inside the window.
    level = liq_at_launch
    k0 = 0
    for k in range(j):
        if events[k].t <= start:
            level = events[k].liq_after
            k0 = k + 1
        else:
            break
    peak, peak_idx = level, k0 - 1       # peak_idx: last event at or before the peak
    for k in range(k0, j):
        if events[k].liq_after >= peak:
            peak, peak_idx = events[k].liq_after, k
    fall = peak - events[j].liq_after
    lp_out = 0.0
    swap_net = 0.0
    for k in range(peak_idx + 1, j + 1):
        e = events[k]
        if e.kind == LP_REMOVE:
            lp_out += -e.dq_usd
        elif e.kind == SWAP:
            swap_net += e.dq_usd
    swap_out = max(0.0, -swap_net)
    lp_share = lp_out / fall if fall > 0 else 0.0
    swap_share = swap_out / fall if fall > 0 else 0.0
    detail = {
        "fall_usd": fall,
        "lp_withdrawn_usd": lp_out,
        "net_sold_usd": swap_out,
        "lp_share": lp_share,
        "swap_share": swap_share,
        "tie_break": False,
    }
    if lp_share > 0.5:
        return PULLED, detail
    if swap_share > 0.5:
        return SOLD, detail
    if not lp_observable:
        return UNOBSERVED, detail
    # Withdrawals are observable and neither mechanism explains more than half
    # (for example the quote asset's own price moved). The larger share decides,
    # and the case is flagged so it can be counted.
    detail["tie_break"] = True
    return (PULLED if lp_share >= swap_share else SOLD), detail
