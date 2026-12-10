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
    adjust: bool = True,
) -> tuple[list[Event], dict]:
    """Rebuild the token's real-liquidity path from its flows.

    Migration: when the curve completes, the quote units it holds move to the
    destination pool. Liquidity rows on the destination pool count on top of
    them: the move itself has no row. A completed curve whose destination is
    not reported moves to the first other pool seen after it completed.

    Opening balances: a pool cannot pay out quote it does not hold. Where the
    rows show a pool paying out more than they brought in, the difference was
    in the pool before its first row (a deposit made when the pool was created
    has no row) and is entered there, as a deposit dated at the pool's first
    row.

    Then each pool is squared with the balance reported for it at the end
    (`end_balances`, quote units by pool), wherever the two differ by
    `RECONCILE_MIN_USD` or more:

    - reported above the rows: the difference was there from the pool's first row;
    - reported below the rows, on a curve still in use or a DEX whose deposits
      and withdrawals have rows (PumpSwap, Meteora DAMM v2): trade rows carry
      what the trader paid or received, fees included, and the fees left the
      pool. The difference is taken off across the pool's trades in proportion
      to the amount traded;
    - reported below the rows on any other DEX: an unseen withdrawal, dated at
      the pool's last row, the latest moment it can have happened. A token with
      such a pool is classified with `lp_observable=False`.

    With `adjust=False` none of the three is applied: the path is what the rows
    alone say. `info` records every inferred amount, for the audit section.
    """
    flows = dedupe(flows)
    if curve_pool and completed_at is not None:
        # Rows on the curve stamped in the second it completed came before the move (the sort is stable).
        flows.sort(key=lambda f: (f.t, not (f.pool == curve_pool and f.t <= completed_at)))
    first_row: dict[str, float] = {}
    for f in flows:
        first_row.setdefault(f.pool, f.t)
    opening: dict[str, float] = {}
    fee: dict[str, float] = {}
    from_reported: dict[str, float] = defaultdict(float)
    gap = None
    for _ in range(40):
        events, info, state = _replay(flows, opening, fee, curve_pool, completed_at, destination_pool)
        if state["short"]:
            for pool, units in state["short"].items():
                opening[pool] = opening.get(pool, 0.0) + units
            continue
        if end_balances is None:
            break

        def usd_per_unit(pool: str) -> float:
            return state["price"].get(state["quote_of"].get(pool), 0.0)

        if gap is None:
            # How far rows, carried units and opening balances alone are from the reported balances.
            gap = sum((end_balances[p] - u) * usd_per_unit(p) for p, u in info["final_units"].items() if p in end_balances)
        if not adjust:
            break
        changed = False
        for pool, units in info["final_units"].items():
            if pool not in end_balances or pool not in first_row or (pool == curve_pool and info["migrated"]):
                continue
            diff = end_balances[pool] - units
            usd = diff * usd_per_unit(pool)
            if usd >= RECONCILE_MIN_USD:
                opening[pool] = opening.get(pool, 0.0) + diff
                from_reported[pool] += diff
                changed = True
            elif usd <= -RECONCILE_MIN_USD and pool not in info["lp_unobservable_pools"] and state["volume"].get(pool, 0.0) > 0.0 and fee.get(pool, 0.0) < 1.0:
                fee[pool] = min(1.0, fee.get(pool, 0.0) - diff / state["volume"][pool])
                changed = True
        if not changed:
            break

    def usd_per_unit(pool: str) -> float:
        return state["price"].get(state["quote_of"].get(pool), 0.0)

    info["reconciled"] = [
        {"pool": pool, "usd": units * usd_per_unit(pool), "dated_at": first_row[pool], "kind": "unseen_deposit"}
        for pool, units in sorted(from_reported.items())
    ] + [
        {"pool": pool, "usd": -share * state["volume"].get(pool, 0.0) * usd_per_unit(pool), "share_of_volume": share, "kind": "fees"}
        for pool, share in sorted(fee.items())
    ]
    info["fee_share"] = dict(sorted(fee.items()))
    info["unreconciled_pools"] = []
    if end_balances is not None:
        info["gap_to_reported_usd"] = gap if gap is not None else 0.0
        info["pools_without_reported_balance"] = sorted(p for p in info["final_units"] if p not in end_balances)
        # Reported below what the rows explain, on a DEX whose withdrawals have no rows.
        shifts: list[tuple[int, float]] = []
        for pool in info["lp_unobservable_pools"]:
            if pool not in end_balances:
                info["unreconciled_pools"].append(pool)
                continue
            usd = (end_balances[pool] - info["final_units"].get(pool, 0.0)) * usd_per_unit(pool)
            if usd > -RECONCILE_MIN_USD or not adjust:
                continue
            last = max(i for i, f in enumerate(flows) if f.pool == pool)
            shifts.append((state["index"][last], usd))
            info["reconciled"].append({"pool": pool, "usd": usd, "dated_at": flows[last].t, "kind": "unseen_withdrawal"})
        if shifts:
            events = [
                Event(e.t, e.kind, e.dq_usd, max(0.0, e.liq_after + sum(usd for at, usd in shifts if at <= i)), e.anomalous)
                for i, e in enumerate(events)
            ]
        info["reported_liquidity_usd"] = sum(end_balances[p] * usd_per_unit(p) for p in end_balances if p in state["quote_of"])
    info["final_liquidity_usd"] = events[-1].liq_after if events else 0.0
    return events, info


def _replay(flows: list[Flow], opening: dict[str, float], fee: dict[str, float], curve_pool, completed_at, destination_pool) -> tuple[list[Event], dict, dict]:
    """One pass over the rows with the given opening balances and fee shares; reports what each pool was short of."""
    reserve: dict[str, float] = defaultdict(float)
    quote_of: dict[str, str] = {}
    price: dict[str, float] = {}
    short: dict[str, float] = defaultdict(float)
    volume: dict[str, float] = defaultdict(float)
    info = {
        "trades": 0,
        "lp_events": 0,
        "non_quote_trades": 0,
        "unseen_inflow_usd": 0.0,       # opening balances with no row, valued when they are entered
        "openings": [],
        "pools": {},
        "migrated": False,
        "migration_deposit_observed": None,
        "carried_units": None,
        "destination_inferred": False,
        "curve_rows_after_completion_usd": 0.0,
        "lp_unobservable_pools": [],
        "curve_units": [],          # (time, quote units on the curve) after each row, until it completes
        "curve_volume_usd": 0.0,    # traded on the curve before it completed
    }

    def total() -> float:
        return sum(units * price.get(quote_of[p], 0.0) for p, units in reserve.items() if p in quote_of)

    first_flow_in = {}
    for f in flows:
        first_flow_in.setdefault(f.pool, f)
    migrated = False
    events: list[Event] = []
    index: list[int] = []           # position in `events` of each flow
    opened: set[str] = set()

    def migrate(to: str | None) -> None:
        nonlocal migrated
        migrated = True
        info["migrated"] = True
        first = first_flow_in.get(to)
        info["migration_deposit_observed"] = first is not None and first.kind == LP_ADD
        if to and curve_pool in quote_of:
            moved = reserve.get(curve_pool, 0.0)
            reserve[curve_pool] = 0.0
            info["carried_units"] = moved
            quote_of.setdefault(to, quote_of[curve_pool])
            reserve[to] += moved

    for f in flows:
        if curve_pool and not migrated:
            on_curve = f.pool == curve_pool
            after = completed_at is not None and f.t >= completed_at and not (on_curve and f.t <= completed_at)
            if destination_pool is not None and (f.pool == destination_pool or after):
                migrate(destination_pool)
            elif destination_pool is None and after and not on_curve:
                info["destination_inferred"] = True
                migrate(f.pool)
        if f.kind == SWAP:
            info["trades"] += 1
            info["non_quote_trades"] += int(f.quote is None)
        else:
            info["lp_events"] += 1
        pool_info = info["pools"].setdefault(f.pool, {"dex": f.dex, "quote": f.quote, "rows": 0, "lp_rows": 0})
        pool_info["rows"] += 1
        pool_info["lp_rows"] += int(f.kind != SWAP)
        if pool_info["dex"] is None and f.dex:
            pool_info["dex"] = f.dex
        if pool_info["quote"] is None and f.quote:
            pool_info["quote"] = f.quote
        dq_usd = 0.0
        if f.quote is not None:
            quote_of.setdefault(f.pool, f.quote)
            if f.price:
                price[f.quote] = f.price
            p = price.get(f.quote, 0.0)
            if f.pool not in opened:
                opened.add(f.pool)
                units = opening.get(f.pool, 0.0)
                if units > 0.0:
                    reserve[f.pool] += units
                    info["openings"].append({"pool": f.pool, "units": units, "usd": units * p, "dated_at": f.t})
                    info["unseen_inflow_usd"] += units * p
                    events.append(Event(f.t, LP_ADD, units * p, total(), False))
            new = reserve[f.pool] + f.dq
            if f.kind == SWAP:
                volume[f.pool] += abs(f.dq)
                new -= fee.get(f.pool, 0.0) * abs(f.dq)       # the part of the trade that did not stay in the pool
            if new < 0:
                # Paid out more than it holds. On the first pass this is how an opening balance is found.
                if f.pool == curve_pool and migrated:
                    info["curve_rows_after_completion_usd"] += -new * p
                elif -new > 1e-9:
                    short[f.pool] += -new
                new = 0.0
            dq_usd = (new - reserve[f.pool]) * p
            reserve[f.pool] = new
        events.append(Event(f.t, f.kind, dq_usd, total(), f.anomalous))
        index.append(len(events) - 1)
        if f.pool == curve_pool and not migrated:
            info["curve_units"].append((f.t, reserve[f.pool]))
            if f.kind == SWAP and f.quote is not None:
                info["curve_volume_usd"] += abs(f.dq) * price.get(f.quote, 0.0)

    if curve_pool and not migrated and completed_at is not None and destination_pool is not None:
        migrate(destination_pool)   # completed with nothing after it: the units now sit in the destination pool, total unchanged
    info["lp_unobservable_pools"] = sorted(
        p for p, d in info["pools"].items()
        if p != curve_pool and d["dex"] not in LP_EVENT_DEXES and not d["lp_rows"] and d["quote"] is not None
    )
    info["final_units"] = {p: u for p, u in reserve.items() if p in quote_of}
    return events, info, {"short": dict(short), "index": index, "price": price, "quote_of": quote_of, "volume": dict(volume)}
