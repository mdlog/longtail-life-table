"""The run: list launches -> draw the sample -> pull status and histories -> build the token table.

Fetching and building are separate on purpose. Fetching writes raw responses
to the append-only store and nothing else. Building reads only the raw store
and the committed plan, so anyone holding the frozen snapshot can rebuild the
token table and every published number without an API key.
"""

from __future__ import annotations

import json
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .adapters import LP_EVENT_DEXES, Flow, build_events, liquidity_flow, parse_ts, trade_flow
from .lifecycle import LP_ADD, SWAP
from .outcomes import outcome_rows
from .store import iter_parts

NET = "solana"
DAY = 86_400.0
TRADE_WINDOW_S = 30 * DAY          # the trades endpoint takes at most 30 days per request
BUCKETS = 32


@dataclass
class Plan:
    """What is counted and what is sampled. Fixed after the probe, before outcomes are pulled."""

    launchpads: list[str]                       # CoinGecko DEX ids treated as launchpads
    windows: list[list[float]]                  # launch windows [start, end) in epoch seconds, listed in full
    per_stratum: dict[str, int | None] = field(default_factory=dict)   # tokens per launch day, by launchpad; None = all
    seed: int = 20261210
    max_trade_pages: int = 400                  # per token and 30-day window (120,000 trades)
    snapshot: float | None = None               # data time: events up to this moment count
    raw_until: float | None = None              # fetch time: responses stored up to this moment are the frozen set

    @classmethod
    def load(cls, path: str | Path) -> "Plan":
        return cls(**json.loads(Path(path).read_text()))

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(asdict(self), indent=1, sort_keys=True) + "\n")


class Progress:
    """Finished fetch tasks, kept on disk so a stopped pull resumes where it was."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._done: dict[str, dict] = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                d = json.loads(line)
                self._done[d["task"]] = d

    def done(self, task: str) -> bool:
        return task in self._done

    def get(self, task: str) -> dict | None:
        return self._done.get(task)

    def mark(self, task: str, **info) -> None:
        with self._lock:
            self._done[task] = {"task": task, **info}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a") as f:
                f.write(json.dumps(self._done[task], sort_keys=True) + "\n")


# -- fetching -------------------------------------------------------------------

def enumerate_window(cg, dex: str, start: float, end: float, *, pad_s: float = 180.0, max_pages: int = 2000, clock=time.time) -> dict:
    """Every pool of one DEX created in [start, end), newest first.

    The endpoint filters by pool age, which moves while we page. Sorting newest
    first means a moving window can only repeat pools, never skip them, and the
    padding covers the far edge. Pools outside [start, end) are dropped later,
    by their own creation time.
    """
    pages = pools = 0
    seen: set[str] = set()
    reason = "max_pages"
    for page in range(1, max_pages + 1):
        now = clock()
        params = {
            "networks": NET,
            "dexes": dex,
            "sort": "pool_created_at_desc",
            "pool_created_hour_min": round(max(0.0, (now - end - pad_s) / 3600.0), 4),
            "pool_created_hour_max": round((now - start + pad_s) / 3600.0, 4),
            "include": "base_token,quote_token,dex",
            "page": page,
        }
        r = cg.get("/onchain/pools/megafilter", params, kind="megafilter", meta={"stage": "enumerate", "dex": dex, "window": [start, end], "page": page})
        if not r.ok:
            reason = f"http_{r.status}"
            break
        data = r.json().get("data", [])
        pages += 1
        if not data:
            reason = "empty_page"
            break
        fresh = [p["attributes"]["address"] for p in data if p["attributes"]["address"] not in seen]
        seen.update(fresh)
        pools += len(fresh)
        oldest = min(parse_ts(p["attributes"]["pool_created_at"]) for p in data)
        if oldest < start - pad_s:
            reason = "past_window"
            break
        if not fresh:
            reason = "page_repeats"
            break
    return {"pages": pages, "pools": pools, "stop": reason, "complete": reason in ("empty_page", "past_window")}


def fetch_status(cg, tokens: list[str], tag: str, batch: int = 30) -> dict:
    ok = 0
    for i in range(0, len(tokens), batch):
        part = tokens[i:i + batch]
        r = cg.get(
            f"/onchain/networks/{NET}/tokens/multi/{','.join(part)}",
            {"include": "top_pools", "include_composition": "true", "include_inactive_source": "true"},
            kind="tokens_multi",
            meta={"stage": "status", "tag": tag, "tokens": part},
        )
        ok += int(r.ok)
    return {"batches": (len(tokens) + batch - 1) // batch, "ok": ok}


def fetch_trades(cg, token: str, t_from: float, t_to: float, max_pages: int = 400) -> dict:
    """All trades of a token in [t_from, t_to], anomalous ones included (they are flagged per row)."""
    pools: dict[str, str] = {}
    rows = pages = 0
    complete = True
    lo = t_from
    while lo < t_to:
        hi = min(lo + TRADE_WINDOW_S, t_to)
        cursor, n = None, 0
        while True:
            params = {"from": int(lo), "to": int(hi), "per_page": 300, "include_anomalous": "true"}
            if cursor:
                params["cursor"] = cursor
            n += 1
            r = cg.get(
                f"/onchain/networks/{NET}/tokens/{token}/trades/range",
                params,
                kind="token_trades_range",
                meta={"stage": "trades", "token": token, "from": int(lo), "to": int(hi), "page": n},
            )
            if not r.ok:
                complete = False
                break
            d = r.json()
            pages += 1
            for row in d.get("data", []):
                rows += 1
                pools[row["attributes"]["pool_address"]] = row["attributes"].get("pool_dex")
            cursor = (d.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
            if n >= max_pages:
                complete = False
                break
        lo = hi
    return {"rows": rows, "pages": pages, "complete": complete, "pools": pools}


def fetch_liquidity(cg, pool: str, token: str, max_pages: int = 400) -> dict:
    cursor, pages, rows, complete = None, 0, 0, True
    while True:
        params = {"per_page": 50}
        if cursor:
            params["cursor"] = cursor
        r = cg.get(
            f"/onchain/networks/{NET}/pools/{pool}/liquidity_events",
            params,
            kind="liquidity_events",
            meta={"stage": "lp", "pool": pool, "token": token, "page": pages + 1},
        )
        if not r.ok:
            complete = False
            break
        d = r.json()
        pages += 1
        rows += len(d.get("data", []))
        cursor = (d.get("meta") or {}).get("next_cursor")
        if not cursor:
            break
        if pages >= max_pages:
            complete = False
            break
    return {"rows": rows, "pages": pages, "complete": complete}


def pull_token(cg, token: str, t0: float, t_to: float, progress: Progress, round_tag: str, max_pages: int, known_pools: dict | None = None) -> None:
    """Trades, then liquidity events for each pool that has them. Resumes from the last finished pull.

    Pools come from the trade rows and from the token's status: a pool can have
    deposits and withdrawals without a single trade.
    """
    task = f"history|{token}|{round_tag}"
    if progress.done(task):
        return
    prev = progress.get(f"history_latest|{token}") or {}
    t_from = prev.get("to", t0 - 60.0)
    tr = fetch_trades(cg, token, t_from, t_to, max_pages)
    pools = {**prev.get("pools", {}), **(known_pools or {}), **tr["pools"]}
    complete = tr["complete"]
    for pool, dex in sorted(pools.items()):
        if dex in LP_EVENT_DEXES:
            complete &= fetch_liquidity(cg, pool, token)["complete"]
    progress.mark(task, complete=complete, rows=tr["rows"])
    if complete:
        progress.mark(f"history_latest|{token}", to=t_to, pools=pools)


def pull(cg, plan: Plan, raw_root: str | Path, work: str | Path, *, round_tag: str, workers: int = 8, clock=time.time, log=print) -> dict:
    """One fetch round: list the launch windows, draw the sample, refresh status, pull histories."""
    progress = Progress(Path(work) / "progress.jsonl")
    for start, end in plan.windows:
        for dex in plan.launchpads:
            task = f"enumerate|{dex}|{int(start)}|{int(end)}"
            if progress.done(task):
                continue
            res = enumerate_window(cg, dex, start, end, clock=clock)
            if res["complete"]:
                progress.mark(task, **res)
            log(f"listed {dex} {_iso(start)}..{_iso(end)}: {res['pools']} pools, {res['pages']} pages, stop={res['stop']}")
    cg.store.flush()
    cohort = parse_cohort(raw_root, plan)
    sample = draw_sample(cohort, plan.per_stratum, plan.seed)
    tokens = sample["token"].tolist()
    log(f"cohort {len(cohort)} tokens, sample {len(tokens)}")
    t_to = clock()
    if not progress.done(f"status|{round_tag}"):
        res = fetch_status(cg, tokens, round_tag)
        if res["ok"] == res["batches"]:
            progress.mark(f"status|{round_tag}", **res)
    cg.store.flush()
    status = parse_status(raw_root)
    t0 = dict(zip(sample["token"], sample["t0"]))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(
            lambda tok: pull_token(cg, tok, t0[tok], t_to, progress, round_tag, plan.max_trade_pages, (status.get(tok) or {}).get("pools")),
            tokens,
        ))
    cg.store.flush()
    return {"cohort": len(cohort), "sample": len(tokens), "pulled_to": t_to}


# -- building (raw store only) ----------------------------------------------------

def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _raw(raw_root, kind: str, until: float | None = None):
    """(meta, body, call_id) of every successful stored response of one kind, in a fixed order."""
    for part in iter_parts(raw_root, kind=kind):
        t = pq.read_table(part, columns=["call_id", "fetched_at", "status", "meta", "body"])
        for call_id, at, status, meta, body in zip(*(t.column(c).to_pylist() for c in t.column_names)):
            if status != 200 or (until is not None and at.timestamp() > until):
                continue
            yield json.loads(meta), body, call_id, at.timestamp()


def parse_cohort(raw_root, plan: Plan) -> pd.DataFrame:
    """Tokens whose first launchpad pool was created inside a listed window."""
    first: dict[str, dict] = {}
    for meta, body, call_id, _ in _raw(raw_root, "megafilter", plan.raw_until):
        if meta.get("stage") != "enumerate":
            continue
        for p in json.loads(body).get("data", []):
            dex = p["relationships"]["dex"]["data"]["id"]
            if dex not in plan.launchpads:
                continue
            created = parse_ts(p["attributes"]["pool_created_at"])
            token = p["relationships"]["base_token"]["data"]["id"].split("_", 1)[1]
            cur = first.get(token)
            if cur is None or (created, p["attributes"]["address"]) < (cur["t0"], cur["pool"]):
                first[token] = {
                    "token": token,
                    "launchpad": dex,
                    "t0": created,
                    "pool": p["attributes"]["address"],
                    "quote": p["relationships"]["quote_token"]["data"]["id"].split("_", 1)[1],
                    "listed_by_call": call_id,
                }
    rows = [r for r in first.values() if any(s <= r["t0"] < e for s, e in plan.windows)]
    cols = ["token", "launchpad", "t0", "pool", "quote", "listed_by_call"]
    return pd.DataFrame(rows, columns=cols).sort_values("token", kind="mergesort").reset_index(drop=True)


def draw_sample(cohort: pd.DataFrame, per_stratum: dict, seed: int) -> pd.DataFrame:
    """Simple random sample within launchpad x launch day (UTC); weight = stratum size / sample size."""
    out = []
    day = (cohort["t0"] // DAY).astype(int)
    for (pad, d), g in cohort.groupby([cohort["launchpad"], day], sort=True):
        n = per_stratum.get(pad)
        g = g.sort_values("token", kind="mergesort")
        if n is not None and len(g) > n:
            rng = np.random.default_rng([seed, int(d), zlib.crc32(pad.encode())])
            g = g.iloc[np.sort(rng.choice(len(g), size=n, replace=False))]
        total = int(((cohort["launchpad"] == pad) & (day == d)).sum())
        out.append(g.assign(weight=total / len(g), stratum_size=total))
    if not out:
        return cohort.assign(weight=[], stratum_size=[])
    return pd.concat(out).sort_values("token", kind="mergesort").reset_index(drop=True)


def parse_status(raw_root, until: float | None = None) -> dict[str, dict]:
    """The latest stored status per token: last trade, launchpad details, pool balances."""
    latest: dict[str, dict] = {}
    for meta, body, call_id, at in _raw(raw_root, "tokens_multi", until):
        if meta.get("stage") != "status":
            continue
        d = json.loads(body)
        pools = {i["id"]: i for i in d.get("included", []) if i.get("type") == "pool"}
        for tok in d.get("data", []):
            a = tok["attributes"]
            if a["address"] in latest and latest[a["address"]]["at"] >= at:
                continue
            balances, dex_of = {}, {}
            for ref in (tok.get("relationships", {}).get("top_pools", {}) or {}).get("data", []):
                pool = pools.get(ref["id"])
                if not pool:
                    continue
                pa_, rel = pool["attributes"], pool.get("relationships", {})
                dex_of[ref["id"].split("_", 1)[1]] = (rel.get("dex", {}).get("data") or {}).get("id")
                base = (rel.get("base_token", {}).get("data") or {}).get("id", "").split("_", 1)[-1]
                side = "quote_token_balance" if base == a["address"] else "base_token_balance"
                if pa_.get(side) not in (None, ""):
                    balances[ref["id"].split("_", 1)[1]] = float(pa_[side])
            lp = a.get("launchpad_details") or {}
            latest[a["address"]] = {
                "at": at,
                "call": call_id,
                "last_trade": float(a["last_trade_timestamp"]) if a.get("last_trade_timestamp") else None,
                "completed_at": parse_ts(lp["completed_at"]) if lp.get("completed_at") else None,
                "destination_pool": lp.get("migrated_destination_pool_address"),
                "end_balances": balances,
                "pools": dex_of,
            }
    return latest


_FLOW_SCHEMA = pa.schema(
    [("token", pa.string()), ("t", pa.float64()), ("kind", pa.int8()), ("pool", pa.string()), ("dex", pa.string()),
     ("quote", pa.string()), ("dq", pa.float64()), ("price", pa.float64()), ("anomalous", pa.bool_()),
     ("tx", pa.string()), ("row_id", pa.string()), ("call", pa.string())]
)


def _bucket_flows(raw_root, work: Path, quotes: dict, wanted: set[str], until: float | None) -> tuple[list[Path], dict]:
    """Pass 1: every trade and liquidity row of a sampled token, written to hash buckets by token."""
    work.mkdir(parents=True, exist_ok=True)
    paths = [work / f"flows-{b:02d}.parquet" for b in range(BUCKETS)]
    writers = [pq.ParquetWriter(p, _FLOW_SCHEMA, compression="zstd") for p in paths]
    pending: list[list[dict]] = [[] for _ in range(BUCKETS)]
    incomplete: dict[str, str] = {}
    last_page: dict[tuple, tuple] = {}

    def emit(token: str, f: Flow | None, call: str) -> None:
        if f is None:
            return
        b = zlib.crc32(token.encode()) % BUCKETS
        pending[b].append({"token": token, **{k: getattr(f, k) for k in ("t", "kind", "pool", "dex", "quote", "dq", "price", "anomalous", "tx", "row_id")}, "call": call})
        if len(pending[b]) >= 50_000:
            writers[b].write_table(pa.Table.from_pylist(pending[b], schema=_FLOW_SCHEMA))
            pending[b].clear()

    for meta, body, call, at in _raw(raw_root, "token_trades_range", until):
        token = meta.get("token")
        if token not in wanted:
            continue
        d = json.loads(body)
        for row in d.get("data", []):
            emit(token, trade_flow(row, token, quotes), call)
        # A window is complete when its last page (by page number, latest fetch) has no next cursor.
        key = (token, meta["from"], meta["to"])
        if key not in last_page or (meta["page"], at) >= last_page[key][:2]:
            last_page[key] = (meta["page"], at, not (d.get("meta") or {}).get("next_cursor"))
    for meta, body, call, at in _raw(raw_root, "liquidity_events", until):
        token = meta.get("token")
        if token not in wanted:
            continue
        for row in json.loads(body).get("data", []):
            emit(token, liquidity_flow(row, meta["pool"], token, quotes), call)
    for b in range(BUCKETS):
        if pending[b]:
            writers[b].write_table(pa.Table.from_pylist(pending[b], schema=_FLOW_SCHEMA))
        writers[b].close()
    covered: dict[str, list] = {}
    for (token, lo, hi), (_, _, closed) in last_page.items():
        covered.setdefault(token, []).append((lo, hi))
        if not closed:
            incomplete[token] = "trade pages cut off"
    return paths, {"covered": covered, "incomplete": incomplete}


PANEL_AGES = (600, 3600, 21_600, 86_400, 259_200)   # the ages at which check (g) reads curves on-chain


def _units_at(path: list, t: float) -> float:
    """Quote units on the curve at time t, from the rebuilt path (zero before the first row)."""
    units = 0.0
    for when, u in path:
        if when > t:
            break
        units = u
    return units


def _covers(spans: list, t0: float, snapshot: float) -> bool:
    """Do the pulled trade windows run from launch to the snapshot without a hole?"""
    spans = sorted(spans)
    if not spans or spans[0][0] > t0 or spans[-1][1] < snapshot - 1:
        return False
    reach = spans[0][1]
    for lo, hi in spans[1:]:
        if lo > reach:
            return False
        reach = max(reach, hi)
    return True


def build(raw_root: str | Path, plan: Plan, quotes: dict, work: str | Path) -> tuple[pd.DataFrame, dict]:
    """Token outcome table for every sensitivity cell, from stored rows only."""
    if plan.snapshot is None:
        raise ValueError("the plan has no snapshot time: freeze the run first")
    work = Path(work)
    cohort = parse_cohort(raw_root, plan)
    sample = draw_sample(cohort, plan.per_stratum, plan.seed)
    status = parse_status(raw_root, plan.raw_until)
    wanted = set(sample["token"])
    paths, cover = _bucket_flows(raw_root, work / "flows", quotes, wanted, plan.raw_until)
    meta_of = sample.set_index("token").to_dict("index")
    rows, diag_tokens = [], []
    excluded: dict[str, str] = dict(cover["incomplete"])
    done: set[str] = set()

    def finish(token: str, flows: list[Flow], calls: set[str]) -> None:
        m, st = meta_of[token], status.get(token)
        done.add(token)
        if token in excluded:
            return
        if st is None:
            excluded[token] = "no status row"
            return
        never_traded = st["last_trade"] is None and not flows
        if not never_traded and not _covers(cover["covered"].get(token, []), m["t0"], plan.snapshot):
            excluded[token] = "trade history does not reach the snapshot"
            return
        flows = [f for f in flows if f.t <= plan.snapshot]
        events, info = build_events(
            flows, curve_pool=m["pool"], completed_at=st["completed_at"], destination_pool=st["destination_pool"], end_balances=st["end_balances"]
        )
        t0 = min([m["t0"]] + [e.t for e in events[:1]])
        reconciled_usd = sum(abs(r["usd"]) for r in info["reconciled"])
        rows.extend(
            outcome_rows(token, m["launchpad"], t0, events, plan.snapshot, weight=m["weight"], lp_observable=not info["lp_unobservable_pools"])
        )
        diag_tokens.append(
            {
                "token": token, "launchpad": m["launchpad"], "t0": t0, "quote": m["quote"], "quote_counts": m["quote"] in quotes,
                "trades": info["trades"], "lp_events": info["lp_events"], "non_quote_trades": info["non_quote_trades"],
                "migrated": info["migrated"], "migration_deposit_observed": info["migration_deposit_observed"],
                "unseen_inflow_usd": info["unseen_inflow_usd"], "gap_to_reported_usd": info.get("gap_to_reported_usd"),
                "final_liquidity_usd": info["final_liquidity_usd"], "lp_unobservable": bool(info["lp_unobservable_pools"]),
                "reconciled_usd": reconciled_usd, "unreconciled_pools": len(info["unreconciled_pools"]),
                "last_trade_reported": st["last_trade"], "last_trade_in_rows": max((f.t for f in flows if f.kind == SWAP), default=None),
                "pool": m["pool"], "completed_at": st["completed_at"],
                "curve_units_at_ages": [_units_at(info["curve_units"], t0 + age) for age in PANEL_AGES],
                "calls": sorted(calls | {st["call"], m["listed_by_call"]}),
            }
        )

    for path in paths:
        t = pq.read_table(path).to_pylist()
        by_token: dict[str, list] = {}
        for r in t:
            by_token.setdefault(r["token"], []).append(r)
        for token in sorted(by_token):
            rs = by_token[token]
            finish(token, [Flow(**{k: r[k] for k in ("t", "kind", "pool", "dex", "quote", "dq", "price", "anomalous", "tx", "row_id")}) for r in rs], {r["call"] for r in rs})
    for token in sorted(wanted - done):
        finish(token, [], set())
    tokens = pd.DataFrame(rows)
    diag = {
        "cohort_tokens": int(len(cohort)),
        "sampled_tokens": int(len(sample)),
        "analysed_tokens": int(len(diag_tokens)),
        "excluded": {reason: int(n) for reason, n in pd.Series(list(excluded.values())).value_counts().items()} if excluded else {},
        "cohort_by_launchpad": {k: int(v) for k, v in cohort["launchpad"].value_counts().items()},
        "sample_by_launchpad": {k: int(v) for k, v in sample["launchpad"].value_counts().items()},
        "strata": [
            {"launchpad": pad, "day": _iso(d * DAY)[:10], "launched": int(g["stratum_size"].iloc[0]), "sampled": int(len(g))}
            for (pad, d), g in sample.groupby([sample["launchpad"], (sample["t0"] // DAY).astype(int)], sort=True)
        ],
        "tokens": pd.DataFrame(diag_tokens),
    }
    return tokens, diag
