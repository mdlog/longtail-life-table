"""API rows -> one token's event history, as METHODS.md defines real liquidity.

Real liquidity is rebuilt from row-level records, never read from a reserve
total (CoinGecko's `reserve_in_usd` for a bonding-curve pool includes the value
of the token's own unsold supply):

* every trade moves the quote asset into or out of a pool: a buy of the token
  adds quote, a sell removes it;
* every liquidity event adds or removes quote directly;
* a bonding-curve pool starts with no real quote; when the curve completes,
  what it holds moves to the destination pool.

The token's real liquidity at any moment is the sum over its pools of the
quote units held, valued at the quote asset's USD price in the latest row.
Pools paired with something that is not a quote asset contribute nothing.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .lifecycle import LP_ADD, LP_REMOVE, SWAP, Event

# DEXes whose add/remove-liquidity transactions the liquidity-events endpoint serves.
LP_EVENT_DEXES = frozenset({"pumpswap", "meteora-damm-v2"})
RECONCILE_MIN_USD = 100.0   # gaps smaller than this are rounding and fees, not missing rows


def parse_ts(s: str | int | float) -> float:
    if isinstance(s, (int, float)):
        return float(s)
    if s.isdigit():
        return float(s)
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def load_quote_assets(path: str | Path = "config/quote_assets.json", network: str = "solana") -> dict[str, str]:
    return dict(json.loads(Path(path).read_text())[network])


def load_committed_quote_assets(path: str | Path = "config/quote_assets.json", network: str = "solana") -> dict[str, str]:
    """The quote assets listed when the methods were first committed (all of them if no such list is kept)."""
    cfg = json.loads(Path(path).read_text())
    return {mint: sym for mint, sym in cfg[network].items() if mint in set(cfg.get(f"{network}_committed", cfg[network]))}


@dataclass(frozen=True)
class Flow:
    t: float
    kind: int               # SWAP, LP_ADD, LP_REMOVE
    pool: str
    dex: str | None
    quote: str | None       # the quote asset's mint, or None when the pair has no recognised quote asset
    dq: float               # signed change in the pool's quote units
    price: float | None     # USD price of the quote asset in this row
    anomalous: bool
    tx: str
    row_id: str


def trade_flow(row: dict, token: str, quotes: dict[str, str]) -> Flow | None:
    """A trade row from `/tokens/{token}/trades/range`, seen from the pool's quote side."""
    a = row["attributes"]
    frm, to = a["from_token_address"], a["to_token_address"]
    if frm == token:        # trader gave the token, the pool paid out the other asset
        other, amount, price, sign = to, a["to_token_amount"], a.get("price_to_in_usd"), -1.0
    elif to == token:       # trader gave the other asset to get the token
        other, amount, price, sign = frm, a["from_token_amount"], a.get("price_from_in_usd"), 1.0
    else:
        return None
    is_quote = other in quotes
    return Flow(
        t=parse_ts(a["block_timestamp"]),
        kind=SWAP,
        pool=a["pool_address"],
        dex=a.get("pool_dex"),
        quote=other if is_quote else None,
        dq=sign * float(amount) if is_quote else 0.0,
        price=float(price) if is_quote and price not in (None, "") else None,
        anomalous=bool(a.get("is_anomalous", False)),
        tx=a.get("tx_hash", ""),
        row_id=row.get("id", ""),
    )


def liquidity_flow(row: dict, pool: str, token: str, quotes: dict[str, str], dex: str | None = None) -> Flow | None:
    """A row from `/pools/{pool}/liquidity_events`."""
    a = row["attributes"]
    if a["base_token_address"] == token:
        other, amount, price = a["quote_token_address"], a["quote_token_amount"], a.get("quote_token_price_in_usd")
    elif a["quote_token_address"] == token:
        other, amount, price = a["base_token_address"], a["base_token_amount"], a.get("base_token_price_in_usd")
    else:
        return None
    is_quote = other in quotes
    add = a["kind"] == "add"
    return Flow(
        t=parse_ts(a["block_timestamp"]),
        kind=LP_ADD if add else LP_REMOVE,
        pool=pool,
        dex=dex,
        quote=other if is_quote else None,
        dq=(1.0 if add else -1.0) * float(amount) if is_quote else 0.0,
        price=float(price) if is_quote and price not in (None, "") else None,
        anomalous=False,
        tx=a.get("tx_hash", ""),
        row_id=row.get("id", ""),
    )


def dedupe(flows: Iterable[Flow]) -> list[Flow]:
    """Rows fetched twice (overlapping pages or reruns) count once; order is time, then row id."""
    seen, out = set(), []
    for f in flows:
        key = (f.kind, f.row_id) if f.row_id else (f.kind, f.tx, f.pool, f.t, f.dq)
        if key not in seen:
            seen.add(key)
            out.append(f)
    out.sort(key=lambda f: (f.t, f.kind != LP_ADD, f.row_id))
    return out


def build_events(
    flows: list[Flow],
    *,
    curve_pool: str | None = None,
    completed_at: float | None = None,
    destination_pool: str | None = None,
    end_balances: dict[str, float] | None = None,
) -> tuple[list[Event], dict]:
    """Rebuild the token's real-liquidity path from its flows.

    Migration: at `completed_at` the curve's quote units leave the curve. If the
    destination pool's opening deposit is in the flows (a liquidity event at or
    before its first trade) that deposit is used; otherwise the units the curve
    held are carried over to the destination pool.

    Pools on a DEX with no liquidity-event rows (anything but the curve,
    PumpSwap and Meteora DAMM v2) are reconciled with the balance reported at
    the end (`end_balances`, quote units by pool): a surplus is an unseen
    deposit, dated at the pool's first row; a shortfall is an unseen withdrawal,
    dated at the pool's last trade, the latest moment it can have happened. A
    token with such a pool is classified with `lp_observable=False`.

    `info` records what could not be reconciled, for the audit section.
    """
    flows = dedupe(flows)
    reserve: dict[str, float] = defaultdict(float)
    quote_of: dict[str, str] = {}
    price: dict[str, float] = {}
    info = {
        "trades": 0,
        "lp_events": 0,
        "non_quote_trades": 0,
        "unseen_inflow_usd": 0.0,
        "pools": {},
        "migrated": False,
        "migration_deposit_observed": None,
        "lp_unobservable_pools": [],
        "unreconciled_pools": [],
        "reconciled": [],
        "curve_units": [],          # (time, quote units on the curve) after each row, until it completes
    }

    def total() -> float:
        return sum(units * price.get(quote_of[p], 0.0) for p, units in reserve.items() if p in quote_of)

    first_flow_in = {}
    for f in flows:
        first_flow_in.setdefault(f.pool, f)
    migrated = False
    events: list[Event] = []

    def migrate() -> None:
        nonlocal migrated
        migrated = True
        info["migrated"] = True
        moved = reserve.get(curve_pool, 0.0)
        reserve[curve_pool] = 0.0
        opening = first_flow_in.get(destination_pool)
        observed = opening is not None and opening.kind == LP_ADD
        info["migration_deposit_observed"] = observed
        if not observed and destination_pool and curve_pool in quote_of:
            quote_of.setdefault(destination_pool, quote_of[curve_pool])
            reserve[destination_pool] += moved

    for f in flows:
        if curve_pool and not migrated and (
            (completed_at is not None and f.t >= completed_at) or (destination_pool is not None and f.pool == destination_pool)
        ):
            migrate()
        if f.kind == SWAP:
            info["trades"] += 1
            info["non_quote_trades"] += int(f.quote is None)
        else:
            info["lp_events"] += 1
        pool_info = info["pools"].setdefault(f.pool, {"dex": f.dex, "quote": f.quote, "rows": 0})
        pool_info["rows"] += 1
        dq_usd = 0.0
        if f.quote is not None:
            quote_of.setdefault(f.pool, f.quote)
            if f.price:
                price[f.quote] = f.price
            p = price.get(f.quote, 0.0)
            new = reserve[f.pool] + f.dq
            if new < 0:
                # The pool paid out quote it was never seen to receive: a deposit we have no row for.
                info["unseen_inflow_usd"] += -new * p
                new = 0.0
            dq_usd = (new - reserve[f.pool]) * p
            reserve[f.pool] = new
        events.append(Event(f.t, f.kind, dq_usd, total(), f.anomalous))
        if f.pool == curve_pool and not migrated:
            info["curve_units"].append((f.t, reserve[f.pool]))

    if curve_pool and not migrated and completed_at is not None and destination_pool is not None:
        migrate()       # completed with nothing after it: the units now sit in the destination pool, total unchanged
    info["lp_unobservable_pools"] = sorted(
        p for p, d in info["pools"].items() if p != curve_pool and d["dex"] not in LP_EVENT_DEXES and d["quote"] is not None
    )
    info["final_units"] = {p: u for p, u in reserve.items() if p in quote_of}
    if end_balances is not None:
        gap = 0.0
        for p in set(end_balances) | set(info["final_units"]):
            q = quote_of.get(p)
            if q is None:
                continue
            gap += (end_balances.get(p, 0.0) - reserve.get(p, 0.0)) * price.get(q, 0.0)
        info["gap_to_reported_usd"] = gap
        # Pools whose deposits and withdrawals have no rows: reconcile with the balance reported now.
        shifts: list[tuple[int, float]] = []
        for p in info["lp_unobservable_pools"]:
            if p not in end_balances:
                info["unreconciled_pools"].append(p)
                continue
            usd = (end_balances[p] - reserve.get(p, 0.0)) * price.get(quote_of[p], 0.0)
            if abs(usd) < RECONCILE_MIN_USD:
                continue
            where = [i for i, f in enumerate(flows) if f.pool == p]
            # More than the rows explain: an unseen deposit, dated at the pool's first row.
            # Less: an unseen withdrawal, dated at the pool's last trade (the latest it can have been).
            at = where[0] if usd > 0 else where[-1]
            shifts.append((at, usd))
            info["reconciled"].append({"pool": p, "usd": usd, "dated_at": flows[at].t, "kind": "unseen_deposit" if usd > 0 else "unseen_withdrawal"})
        if shifts:
            events = [
                Event(e.t, e.kind, e.dq_usd, max(0.0, e.liq_after + sum(usd for at, usd in shifts if at <= i)), e.anomalous)
                for i, e in enumerate(events)
            ]
    info["final_liquidity_usd"] = events[-1].liq_after if events else 0.0
    return events, info
