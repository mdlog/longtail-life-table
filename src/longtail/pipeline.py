"""The run: list launches -> draw the sample -> pull status and histories -> build the token table.

Fetching and building are separate on purpose. Fetching writes raw responses
to the append-only store and nothing else. Building reads only the raw store
and the committed plan, so anyone holding the frozen snapshot can rebuild the
token table and every published number without an API key.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import chain
from .analysis import HEADLINE
from .cg import BudgetExceeded
from .adapters import LP_EVENT_DEXES, Flow, build_events, liquidity_flow, parse_ts, trade_flow
from .lifecycle import LP_ADD, SWAP
from .outcomes import outcome_rows
from .store import iter_parts

NET = "solana"
DAY = 86_400.0
# The trades endpoint accepts 30 days per request, but for tokens the pool list no longer carries it
# times out on spans much over a week (probe/probe_followup.json); a span that still times out is halved.
TRADE_WINDOW_S = 7 * DAY
TRADE_WINDOW_MIN_S = 6 * 3600.0
TRADE_TAIL_S = 3600.0              # trades are pulled to one hour past the token's reported last trade
RETRY_SMALLER = (408, 500, 502, 503, 504)

# The pool list keeps a pool for about seven days after its last trade (probe/probe_followup.json):
# a launch can only be listed while it is younger than that, and a never-traded one not at all.
LIST_MAX_AGE_S = 6.75 * DAY        # a listing made later than this after creation is not relied on
LIST_MIN_AGE_S = 1.0 * DAY         # younger launches are still being added to the list
SLICE_S = {"pump-fun": 300.0, "meteora-dbc": 3600.0}
SLICE_DEFAULT_S = 6 * 3600.0
BUCKETS = 32


@dataclass
class Plan:
    """What is counted and what is sampled. Fixed after the probe, before outcomes are pulled."""

    launchpads: list[str]                       # CoinGecko DEX ids treated as launchpads
    windows: list[list[float]]                  # launch windows [start, end) in epoch seconds, listed in full
    per_stratum: dict[str, int | None] = field(default_factory=dict)   # tokens per launch day, by launchpad; None = all
    seed: int = 20261210
    max_trade_pages: int = 400                  # pages to one request (120,000 trades); a request that needs more is continued, not dropped
    max_token_pages: int = 3000                 # pages to one token in one round (900,000 trades); past it the token is left out and counted
    snapshot: float | None = None               # data time: events up to this moment count
    raw_until: float | None = None              # fetch time: responses stored up to this moment are the frozen set
    # pump.fun launches taken from the chain itself (every creation, traded or not), sampled per UTC day
    created_windows: list[list[float]] = field(default_factory=list)
    created_per_day: int = 300
    # a launch list is relied on only if it was recorded when the launches were between these ages
    list_min_age_s: float = LIST_MIN_AGE_S
    list_max_age_s: float = LIST_MAX_AGE_S
    list_slice_s: dict[str, float] = field(default_factory=dict)       # slice length by DEX, where it differs from the default
    # the latest round asked for every token's trades right up to the snapshot (no cut at the reported last trade)
    full_history: bool = False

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


def list_launches(cg, dexes: list[str], start: float, end: float, work: str | Path, *, workers: int = 8, clock=time.time, log=print, slice_s: dict | None = None) -> dict:
    """Record the pool list for every slice of [start, end) not yet recorded, oldest slices first.

    Fetching only: the rows go to the raw store, and `parse_cohort` reads them
    back later. A slice that hits the paging limit is split in two and listed again.
    """
    progress = Progress(Path(work) / "list_progress.jsonl")
    recorded: dict[str, list] = {}
    for d in progress._done.values():
        if "dex" in d:
            recorded.setdefault(d["dex"], []).append([d["start"], d["end"]])
    recorded = {dex: _merge(v) for dex, v in recorded.items()}
    tasks = []
    for dex in dexes:
        step = float({**SLICE_S, **(slice_s or {})}.get(dex, SLICE_DEFAULT_S))
        edge = (start // step) * step
        while edge < end:
            a, b = max(edge, start), min(edge + step, end)      # slices sit on fixed boundaries; the two ends are clipped
            # a stretch already recorded is not listed again, whatever slice length it was recorded with
            if b - a >= 1 and not any(x <= a and b <= y for x, y in recorded.get(dex, [])):
                tasks.append((a, dex, b))
            edge += step
    tasks.sort()
    stats = {"slices": len(tasks), "pages": 0, "pools": 0, "too_old": 0, "failed": 0}
    lock = threading.Lock()

    def run(task) -> None:
        a, dex, b = task
        stack = [(a, b)]
        pages = pools = 0
        ok, oldest_age = True, 0.0
        while stack:
            x, y = stack.pop()
            oldest_age = max(oldest_age, clock() - x)
            res = enumerate_window(cg, dex, x, y, clock=clock)
            pages += res["pages"]
            pools += res["pools"]
            if not res["complete"]:
                if res["stop"] in ("page_repeats", "max_pages") and y - x > 30:
                    mid = (x + y) / 2
                    stack += [(x, mid), (mid, y)]
                else:
                    ok = False
        with lock:
            stats["pages"] += pages
            stats["pools"] += pools
            stats["failed"] += int(not ok)
            stats["too_old"] += int(oldest_age > LIST_MAX_AGE_S)
        if ok:
            info = dict(dex=dex, start=a, end=b, pages=pages, pools=pools, age_at_listing_s=round(oldest_age), listed_at=clock())
            # recorded as listed only once its pages are on disk: a stopped run lists a slice again, it never skips one
            cg.store.when_stored(lambda: progress.mark(f"{dex}|{a:.0f}|{b:.0f}", **info))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, _ in enumerate(ex.map(run, tasks), 1):
            if i % 200 == 0:
                log(f"listed {i} of {len(tasks)} slices; pools so far {stats['pools']}")
    cg.store.flush()
    return stats


def fetch_status(cg, tokens: list[str], tag: str, batch: int = 50) -> dict:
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


def fetch_trades(cg, token: str, t_from: float, t_to: float, max_pages: int = 400, max_token_pages: int | None = None) -> dict:
    """All trades of a token in [t_from, t_to], anomalous ones included (they are flagged per row).

    Asked for in spans of at most a week. A span the server gives up on is
    halved and asked again; one that still fails at six hours is recorded as
    a hole, and the token's history is then incomplete.

    A span with more trades than `max_pages` pages hold is not dropped. Rows
    come newest first, so the pages in hand reach from the end of the span down
    to the oldest row received; what lies below that row is asked for as a span
    of its own. Only a token that needs more than `max_token_pages` pages in
    all is given up on.
    """
    pools: dict[str, str] = {}
    rows = pages = 0
    complete = True
    span = TRADE_WINDOW_S
    stretches = [(t_from, t_to)]                      # still to ask for; the last one is worked on first
    while stretches:
        lo, end = stretches.pop()
        while lo < end:
            hi = min(lo + span, end)
            cursor, n, failed, shrink, oldest = None, 0, False, False, None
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
                    shrink = r.status in RETRY_SMALLER and (hi - lo) > TRADE_WINDOW_MIN_S
                    failed = not shrink
                    break
                d = r.json()
                pages += 1
                for row in d.get("data", []):
                    rows += 1
                    pools[row["attributes"]["pool_address"]] = row["attributes"].get("pool_dex")
                cursor = (d.get("meta") or {}).get("next_cursor")
                if not cursor:
                    break
                if max_token_pages is not None and pages >= max_token_pages:
                    failed = True                         # too busy to pull at all: left out, and counted
                    break
                if n >= max_pages:
                    oldest = min((parse_ts(row["attributes"]["block_timestamp"]) for row in d.get("data", [])), default=None)
                    break
            if shrink:
                span = max(TRADE_WINDOW_MIN_S, (hi - lo) / 2)
                continue                                  # same start, shorter span
            if failed and max_token_pages is not None and pages >= max_token_pages:
                return {"rows": rows, "pages": pages, "complete": False, "pools": pools}
            if not failed and oldest is not None:
                if int(lo) < int(oldest) < int(hi):
                    stretches.append((hi, end))           # what follows this span, for afterwards
                    end = float(int(oldest))              # the rows of that second are asked for again in full
                    span = max(60.0, hi - oldest)         # about as long as the pages in hand turned out to reach
                    continue
                failed = int(oldest) >= int(hi)           # every page was the same second of trades: nothing to split
            complete &= not failed
            lo = hi
            span = min(TRADE_WINDOW_S, span * 2)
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


CONTROL_ONE_IN = 20


def is_control(token: str) -> bool:
    """One token in twenty is pulled right up to the snapshot, to test the rule that nothing follows the reported last trade."""
    return zlib.crc32(token.encode()) % CONTROL_ONE_IN == 0


def needs_full_history(st: dict | None) -> bool:
    """Is the reported last trade no guide to where this token's trades end?

    The pilot pull showed that `last_trade_timestamp` stops at the launch pool:
    a token that has moved to a DEX pool keeps trading there while the field
    stays at the migration. So a token whose curve is complete, that has a
    destination pool, that has any number of pools other than one, or that
    reports volume in the last day its last-trade time cannot account for, is
    pulled right up to the snapshot.
    """
    if st is None:
        return False
    if st.get("completed") or st.get("completed_at") is not None or st.get("destination_pool"):
        return True
    if len(st.get("pools") or {}) != 1:
        return True
    last = st.get("last_trade")
    return bool((st.get("volume_h24") or 0.0) > 0.0 and (last is None or last < st["at"] - DAY - 3600.0))


def trades_end(t0: float, t_to: float, last_trade: float | None, control: bool = False) -> float:
    """How far a token's trades are asked for: one hour past its reported last trade.

    A token CoinGecko reports no trade for is asked for its first week only,
    which confirms there is none. Control tokens are asked for everything.
    """
    if control:
        return t_to
    if last_trade is None:
        return min(t_to, t0 + TRADE_WINDOW_S)
    return min(t_to, last_trade + TRADE_TAIL_S)


POOLS_PER_CALL = 30


def fetch_pools(cg, pools: list[str], token: str, tag: str) -> dict:
    """Balances of pools the token's status did not list: it names only the token's top pools."""
    answered = 0
    complete = True

    def ask(part: list[str]) -> None:
        nonlocal answered, complete
        r = cg.get(
            f"/onchain/networks/{NET}/pools/multi/{','.join(part)}",
            {"include": "dex", "include_composition": "true"},
            kind="pools_multi",
            meta={"stage": "pools", "tag": tag, "token": token, "pools": part},
        )
        if r.ok:
            answered += len(r.json().get("data", []))
        elif len(part) > 1 and r.status in (400, 414, 422):       # too many addresses for one call
            ask(part[: len(part) // 2])
            ask(part[len(part) // 2:])
        else:
            complete = False

    for i in range(0, len(pools), POOLS_PER_CALL):
        ask(pools[i:i + POOLS_PER_CALL])
    return {"asked": len(pools), "answered": answered, "complete": complete}


def pull_token(cg, token: str, t0: float, t_to: float, progress: Progress, round_tag: str, max_pages: int, known_pools: dict | None = None, last_trade: float | None = None, full: bool = False, max_token_pages: int | None = None) -> None:
    """Trades, then liquidity events for each pool that has them, then the balance of every pool
    the status did not report. Resumes from the last finished pull.

    Pools come from the trade rows and from the token's status: a pool can have
    deposits and withdrawals without a single trade.
    """
    task = f"history|{token}|{round_tag}"
    if progress.done(task):
        return
    prev = progress.get(f"history_latest|{token}") or {}
    t_from = prev.get("to", t0 - 60.0)
    t_end = max(t_from, trades_end(t0, t_to, last_trade, full or is_control(token)))
    tr = fetch_trades(cg, token, t_from, t_end, max_pages, max_token_pages) if t_end > t_from else {"rows": 0, "complete": True, "pools": {}}
    pools = {**prev.get("pools", {}), **(known_pools or {}), **tr["pools"]}
    complete = tr["complete"]
    for pool, dex in sorted(pools.items()):
        if dex in LP_EVENT_DEXES:
            complete &= fetch_liquidity(cg, pool, token)["complete"]
    unreported = sorted(p for p in pools if p not in (known_pools or {}))
    if unreported:
        complete &= fetch_pools(cg, unreported, token, round_tag)["complete"]
    def finished() -> None:
        progress.mark(task, complete=complete, rows=tr["rows"])
        if complete:
            progress.mark(f"history_latest|{token}", to=t_end, pools=pools)

    # Marked as pulled only once the responses are on disk. Marked before, a run stopped in between
    # would leave the next one starting after trades that were never stored.
    cg.store.when_stored(finished)


def pull_created(rpc, plan: Plan, raw_root: str | Path, work: str | Path, *, workers: int = 2, clock=time.time, log=print) -> dict:
    """The pump.fun launch list from the chain: every signature page of each window, then the sampled transactions."""
    progress = Progress(Path(work) / "created_progress.jsonl")
    flush = threading.Lock()

    def list_window(window) -> None:
        start, end = window
        key = f"created_pages|{int(start)}|{int(end)}"
        st = progress.get(key) or {}
        if st.get("done"):
            return
        run = st.get("run") or f"{int(time.time())}"

        def on_page(x: dict) -> None:
            # The store is written before the progress file, so a stopped run can only repeat pages, never skip one.
            if x["done"] or x["page"] % 25 == 0:
                with flush:
                    rpc.store.flush()
                progress.mark(key, **x)
                if x["done"] or x["page"] % 100 == 0:
                    log(f"creation list {_iso(start)}..{_iso(end)}: page {x['page']}{' (complete)' if x['done'] else ''}")

        try:
            chain.list_creation_pages(rpc, int(start), int(end), run=run, resume=st if st.get("before") else None, on_page=on_page)
        except chain.RpcError as e:
            log(f"creation list {_iso(start)}..{_iso(end)} stopped: {e}; the next run resumes it")

    ready = [w for w in plan.created_windows if w[1] <= clock() - 900.0]      # the window must be over and finalized
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(list_window, ready))
    rpc.store.flush()
    picked = created_sample_signatures(raw_root, plan)
    have = set()
    for meta, body, _, _ in _raw(raw_root, chain.CREATION_TX_KIND, None):
        if json.loads(body).get("result"):
            have.add(meta.get("signature"))
    todo = [sig for sig in picked if sig not in have]

    def one(sig: str) -> None:
        try:
            chain.creation_tx(rpc, sig)
        except chain.RpcError:
            pass

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, _ in enumerate(ex.map(one, todo), 1):
            if i % 1000 == 0:
                log(f"creation transactions: {i} of {len(todo)}")
    rpc.store.flush()
    return {"windows_listed": len(ready), "sampled": len(picked), "already_stored": len(picked) - len(todo), "fetched_now": len(todo)}


STAGES = ("lists", "created", "outcomes")


def pull(cg, plan: Plan, raw_root: str | Path, work: str | Path, *, round_tag: str, workers: int = 8, clock=time.time, log=print, rpc=None, stages: tuple = STAGES, full: bool = False, full_tokens: frozenset | set = frozenset(), full_unpulled: bool = False) -> dict:
    """One fetch round: record the launch lists within reach, draw the samples, refresh status, pull histories.

    `stages` limits the round: "lists" (CoinGecko's pool list), "created" (the
    pump.fun launch list from the chain), "outcomes" (status, trades,
    liquidity events and pool balances of the sampled tokens). With `full`,
    every token's trades are asked for right up to the round's data time; without
    it a token still on its launch pool is cut an hour after its reported last trade.
    `full_tokens` names tokens to pull in full all the same, and `full_unpulled`
    does so for every token that has no finished pull yet (Amendment 11).
    """
    progress = Progress(Path(work) / "progress.jsonl")
    now = clock()
    # A round reads everything stored so far, this round's own lists included. `raw_until` is the
    # frozen time of the round before: reading the lists only up to it drew the sample one round
    # late, and the build in between left the newest launches out as "no status row".
    plan = replace(plan, raw_until=None)
    if "lists" in stages:
        for start, end in plan.windows:
            a, b = max(start, now - plan.list_max_age_s), min(end, now - plan.list_min_age_s)
            if b > a:
                res = list_launches(cg, plan.launchpads, a, b, work, workers=workers, clock=clock, log=log, slice_s=plan.list_slice_s)
                log(f"launch lists {_iso(a)}..{_iso(b)}: {res}")
        cg.store.flush()
        log(f"stream launches: {fetch_stream_dexes(cg, raw_root, until=launch_window_end(plan))}")
        cg.store.flush()
    if "created" in stages and plan.created_windows and rpc is not None:
        log(f"chain cohort: {pull_created(rpc, plan, raw_root, work, clock=clock, log=log)}")
    cohort = parse_cohort(raw_root, plan)
    sample = draw_sample(cohort, plan.per_stratum, plan.seed)
    t0 = dict(zip(sample["token"], sample["t0"]))
    created_n = 0
    if plan.created_windows:
        created, _ = parse_created(raw_root, plan)
        created_n = len(created)
        for tok, t in zip(created["token"], created["t0"]):
            t0[tok] = min(t, t0.get(tok, t))
    tokens = sorted(t0)
    log(f"listed cohort {len(cohort)} tokens, sample {len(sample)}; chain cohort sample {created_n}; tokens to pull {len(tokens)}")
    if "outcomes" not in stages:
        return {"cohort": len(cohort), "sample": len(sample), "created_sample": created_n, "pulled_to": None, "stopped": None}
    # One data time per round: a round continued later (the sample grew) keeps the time it started with.
    started = progress.get(f"round|{round_tag}")
    if started is None:
        progress.mark(f"round|{round_tag}", t_to=clock())
        started = progress.get(f"round|{round_tag}")
    t_to = started["t_to"]
    asked = set()
    for meta in _raw_meta(raw_root, "tokens_multi"):
        if meta.get("stage") == "status" and meta.get("tag") == round_tag:
            asked.update(meta.get("tokens", []))
    missing = [t for t in tokens if t not in asked]
    if missing:
        log(f"status: {len(missing)} tokens to ask for")
        fetch_status(cg, missing, round_tag)
    cg.store.flush()
    status = parse_status(raw_root)

    def one(tok: str) -> None:
        st = status.get(tok) or {}
        whole = full or tok in full_tokens or needs_full_history(status.get(tok))
        whole = whole or (full_unpulled and progress.get(f"history_latest|{tok}") is None)
        # Trades run on to the moment the balances were reported, so that rows and balances describe the same instant.
        pull_token(
            cg, tok, t0[tok], max(t_to, st.get("at") or t_to), progress, round_tag, plan.max_trade_pages,
            st.get("pools"), st.get("last_trade"), whole, plan.max_token_pages,
        )

    # Out of credits part way: the round ends with what it has. The tokens it did not reach have no
    # finished pull, and the build leaves them out and counts them.
    stopped = None
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one, tokens))
    except BudgetExceeded as e:
        stopped = "credits"
        log(f"ROUND STOPPED, out of credits: {e}")
    cg.store.flush()
    return {"cohort": len(cohort), "sample": len(sample), "created_sample": created_n, "pulled_to": t_to, "stopped": stopped}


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


def _raw_meta(raw_root, kind: str):
    """The caller's notes on every successful stored response of one kind, without reading the bodies."""
    for part in iter_parts(raw_root, kind=kind):
        t = pq.read_table(part, columns=["status", "meta"])
        for status, meta in zip(t.column("status").to_pylist(), t.column("meta").to_pylist()):
            if status == 200:
                yield json.loads(meta)


def _merge(spans: list) -> list[list[float]]:
    out: list[list[float]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def listing_coverage(raw_root, plan: Plan) -> dict[str, list[list[float]]]:
    """For each launchpad, the stretches of time whose launch list was recorded in full and in time.

    A slice counts when its last stored page ended the listing (an empty page,
    or pools older than the slice) and it was recorded while its launches were
    between the plan's minimum and maximum listing age.
    """
    last: dict[tuple, tuple] = {}
    for meta, body, _, at in _raw(raw_root, "megafilter", plan.raw_until):
        if meta.get("stage") != "enumerate":
            continue
        a, b = meta["window"]
        data = json.loads(body).get("data", [])
        ended = not data or min(parse_ts(x["attributes"]["pool_created_at"]) for x in data) < a - 180.0
        key = (meta["dex"], a, b, round(at // 3600))          # one listing run of one slice
        if key not in last or meta["page"] >= last[key][0]:
            last[key] = (meta["page"], ended, at)
    spans: dict[str, list] = {}
    for (dex, a, b, _), (_, ended, at) in last.items():
        if ended and at - a <= plan.list_max_age_s and at - b >= plan.list_min_age_s:
            spans.setdefault(dex, []).append([a, b])
    return {dex: _merge(v) for dex, v in spans.items()}


def _coverage_share(raw_root, plan: Plan) -> dict:
    """Per launchpad with any listing: the share of the launch window (up to the youngest listable launch) recorded in time."""
    limit = (plan.snapshot or time.time()) - plan.list_min_age_s
    target = sum(max(0.0, min(e, limit) - s) for s, e in plan.windows)
    out = {}
    for dex, spans in sorted(listing_coverage(raw_root, plan).items()):
        got = sum(max(0.0, min(b, e, limit) - max(a, s)) for a, b in spans for s, e in plan.windows)
        out[dex] = {"share": got / target if target else None, "stretches": len(spans)}
    return out


def parse_cohort(raw_root, plan: Plan) -> pd.DataFrame:
    """Tokens whose first launchpad pool was created inside a listed window that was recorded in full."""
    covered = listing_coverage(raw_root, plan)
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
    rows = [
        r for r in first.values()
        if any(s <= r["t0"] < e for s, e in plan.windows) and any(a <= r["t0"] < b for a, b in covered.get(r["launchpad"], []))
    ]
    cols = ["token", "launchpad", "t0", "pool", "quote", "listed_by_call"]
    return pd.DataFrame(rows, columns=cols).sort_values("token", kind="mergesort").reset_index(drop=True)


# -- the OnchainNewToken stream ---------------------------------------------------

STREAM_GAP_S = 90.0         # the stream pings every 10 s: a longer silence means it was not connected
STREAM_EDGE_S = 120.0       # launches this close to a reconnect are left out (delivery lag)


def stream_launches(raw_root, until: float | None = None) -> tuple[list[dict], list[list[float]]]:
    """Every `launchpad_new` event the stream delivered, and the stretches it was connected."""
    from .store import read_rows

    t = read_rows(raw_root, source="coingecko-ws", kind="onchain_new_token", columns=["fetched_at", "body"])
    at = [x.timestamp() for x in t.column("fetched_at").to_pylist()]
    bodies = t.column("body").to_pylist()
    order = sorted(range(len(at)), key=lambda i: at[i])
    stretches: list[list[float]] = []
    events: dict[str, dict] = {}
    for i in order:
        if until is not None and at[i] > until:
            break
        if stretches and at[i] - stretches[-1][1] <= STREAM_GAP_S:
            stretches[-1][1] = at[i]
        else:
            stretches.append([at[i], at[i]])
        b = bodies[i]
        d = json.loads(b.decode() if isinstance(b, (bytes, bytearray)) else b)
        if d.get("ty") == "launchpad_new" and d.get("ta") and d.get("pa"):
            events.setdefault(d["ta"], {"token": d["ta"], "pool": d["pa"], "t": float(d["t"]), "received": at[i]})
    return sorted(events.values(), key=lambda e: (e["t"], e["token"])), stretches


STREAM_DEX_TRIES = 3


def launch_window_end(plan: Plan) -> float | None:
    """The moment the last launch window closes: a launch after it is in no launch list and in no share."""
    ends = [b for _, b in plan.windows] + [b for _, b in (plan.created_windows or [])]
    return max(ends) if ends else None


def fetch_stream_dexes(cg, raw_root, batch: int = POOLS_PER_CALL, until: float | None = None) -> dict:
    """The launchpad of every pool the stream announced: the stream names the pool, not its DEX.

    A pool asked for in its first seconds may not be known yet; one left unanswered is asked
    again at the next round, up to `STREAM_DEX_TRIES` times. A launch announced at or after
    `until` (the end of the launch window) is not asked about: no credit goes on a launch
    that cannot enter a share."""
    asked: dict[str, int] = {}
    answered: set[str] = set()
    for meta, body, _, _ in _raw(raw_root, "pools_multi"):
        if meta.get("stage") != "stream_dex":
            continue
        for pool in meta.get("pools", []):
            asked[pool] = asked.get(pool, 0) + 1
        answered.update(row["attributes"]["address"] for row in json.loads(body).get("data", []))
    events, _ = stream_launches(raw_root)
    if until is not None:
        events = [e for e in events if e["t"] < until]
    todo = sorted(p for p in {e["pool"] for e in events} if p not in answered and asked.get(p, 0) < STREAM_DEX_TRIES)
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        cg.get(f"/onchain/networks/{NET}/pools/multi/{','.join(part)}", {"include": "dex"}, kind="pools_multi", meta={"stage": "stream_dex", "pools": part})
    return {"announced_pools": len({e["pool"] for e in events}), "asked_now": len(todo)}


def stream_table(raw_root, plan: Plan) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Launches the stream announced, matched against the pool list and the chain count.

    One row per announced launch: its launchpad, whether the stream was connected
    around it, whether that launchpad's pool list was recorded in time for it, and
    whether the pool list carried it (which it does only for a launch that traded).
    And one row per connected stretch: pump.fun launches the stream announced and
    those the chain shows, where the chain list is complete.
    """
    events, stretches = stream_launches(raw_root, plan.raw_until)
    end = launch_window_end(plan)
    if end is not None:
        # the recorder may run on after the launch window has closed; what it hears then is in no launch list
        events = [e for e in events if e["t"] < end]
        stretches = [[a, min(b, end)] for a, b in stretches if a < end]
    dex_of: dict[str, str] = {}
    for meta, body, _, _ in _raw(raw_root, "pools_multi", plan.raw_until):
        if meta.get("stage") != "stream_dex":
            continue
        for row in json.loads(body).get("data", []):
            dex_of[row["attributes"]["address"]] = ((row.get("relationships", {}).get("dex") or {}).get("data") or {}).get("id")
    covered = listing_coverage(raw_root, plan)
    listed = set(parse_cohort(raw_root, plan)["token"])
    inner = [[a + STREAM_EDGE_S, b - STREAM_EDGE_S if end is None or b < end else b] for a, b in stretches if b - a > 2 * STREAM_EDGE_S]
    rows = []
    for e in events:
        dex = dex_of.get(e["pool"])
        rows.append({
            "token": e["token"], "t": e["t"], "launchpad": dex,
            "connected": any(a <= e["t"] < b for a, b in inner),
            "listing_recorded": dex is not None and any(a <= e["t"] < b for a, b in covered.get(dex, [])) and any(s <= e["t"] < x for s, x in plan.windows),
            "in_pool_list": e["token"] in listed,
        })
    launches = pd.DataFrame(rows, columns=["token", "t", "launchpad", "connected", "listing_recorded", "in_pool_list"])
    listing = created_listing(raw_root, plan, keep_times=True) if plan.created_windows else {"windows": [], "times": []}
    chain_times = np.sort(np.asarray(listing["times"], dtype=float))
    complete = [(w["start"], w["end"]) for w in listing["windows"] if w["complete"]]
    srows = []
    for a, b in inner:
        in_chain = any(s <= a and b <= e for s, e in complete)
        pump = launches[(launches["launchpad"] == "pump-fun") & (launches["t"] >= a) & (launches["t"] < b)]
        srows.append({
            "start": a, "end": b,
            "pump_fun_announced": int(len(pump)),
            "pump_fun_on_chain": int(np.searchsorted(chain_times, b) - np.searchsorted(chain_times, a)) if in_chain else None,
        })
    return launches.sort_values(["t", "token"], kind="mergesort").reset_index(drop=True), pd.DataFrame(srows, columns=["start", "end", "pump_fun_announced", "pump_fun_on_chain"])


# -- the pump.fun launch list from the chain ---------------------------------------

def _rank(seed: int, signature: str) -> int:
    """A fixed pseudo-random rank per transaction: the n lowest ranks of a day are a simple random sample of it."""
    return int.from_bytes(hashlib.blake2b(f"{seed}|{signature}".encode(), digest_size=8).digest(), "big")


def created_listing(raw_root, plan: Plan, keep_times: bool = False) -> dict:
    """Per UTC day of the chain windows: creations counted, and the sampled signatures, from stored pages only.

    With `keep_times`, also the time of every successful creation in the windows listed in full."""
    runs: dict[tuple, dict] = {}
    for meta, body, _, at in _raw(raw_root, chain.CREATION_PAGE_KIND, plan.raw_until):
        if meta.get("stage") != "created":
            continue
        res = json.loads(body).get("result")
        if res is None:
            continue
        start, end = meta["window"]
        run = runs.setdefault((start, end, meta.get("run", "0")), {"pages": set(), "anchor_time": meta.get("anchor_time"), "min_time": float("inf"), "short": False, "first_at": at, "days": {}, "times": []})
        if meta["page"] in run["pages"]:
            continue                                    # a page fetched again after an interrupted run: same rows
        run["pages"].add(meta["page"])
        run["first_at"] = min(run["first_at"], at)
        run["short"] |= len(res) == 0                     # an empty page: the address has no older transactions
        for x in res:
            t = x.get("blockTime")
            if t is None:
                continue
            run["min_time"] = min(run["min_time"], t)
            if not (start <= t < end):
                continue
            day = run["days"].setdefault(int(t // DAY), {"created": 0, "failed": 0, "heap": []})
            if x.get("err") is not None:
                day["failed"] += 1
                continue
            day["created"] += 1
            if keep_times:
                run["times"].append(t)
            item = (-_rank(plan.seed, x["signature"]), x["signature"], t)       # max-heap on rank: keeps the lowest
            if len(day["heap"]) < plan.created_per_day:
                heapq.heappush(day["heap"], item)
            elif item > day["heap"][0]:
                heapq.heapreplace(day["heap"], item)
    out = {"windows": [], "days": {}, "times": []}
    for start, end in plan.created_windows:
        best = None
        for (a, b, name), run in runs.items():
            complete = (
                (a, b) == (start, end) and run["pages"] == set(range(len(run["pages"])))
                and (run["anchor_time"] or 0) >= end and (run["min_time"] < start or run["short"])
            )
            if complete and (best is None or run["first_at"] > best["first_at"]):
                best = run
        out["windows"].append({"start": start, "end": end, "complete": best is not None, "pages": len(best["pages"]) if best else 0})
        if best is None:
            continue
        out["times"].extend(best["times"])
        for d, day in best["days"].items():
            if start <= d * DAY and (d + 1) * DAY <= end:                         # whole days only
                picks = sorted((sig, t) for _, sig, t in day["heap"])
                out["days"][d] = {"created": day["created"], "failed": day["failed"], "sampled": picks}
    return out


def created_sample_signatures(raw_root, plan: Plan) -> list[str]:
    return sorted(sig for day in created_listing(raw_root, plan)["days"].values() for sig, _ in day["sampled"])


def parse_created(raw_root, plan: Plan) -> tuple[pd.DataFrame, dict]:
    """The sampled pump.fun creations with their mint and curve, read from the stored transactions."""
    listing = created_listing(raw_root, plan)
    wanted = {sig: (d, t) for d, day in listing["days"].items() for sig, t in day["sampled"]}
    found: dict[str, dict] = {}
    for meta, body, call_id, _ in _raw(raw_root, chain.CREATION_TX_KIND, plan.raw_until):
        sig = meta.get("signature")
        if sig not in wanted or sig in found:
            continue
        tx = json.loads(body).get("result")
        if not tx:
            continue
        made = chain.pump_creations_in_tx(tx)
        found[sig] = {"call": call_id, "made": made, "t": tx.get("blockTime") or wanted[sig][1]}
    rows, problems = [], {"transaction not stored": 0, "no creation in the transaction": 0, "several creations in one transaction": 0}
    resolved_by_day: dict[int, int] = {}
    for sig, (d, _) in wanted.items():
        f = found.get(sig)
        if f is None:
            problems["transaction not stored"] += 1
            continue
        if not f["made"]:
            problems["no creation in the transaction"] += 1
            continue
        problems["several creations in one transaction"] += int(len(f["made"]) > 1)
        resolved_by_day[d] = resolved_by_day.get(d, 0) + 1
        rows.append({"token": f["made"][0]["mint"], "launchpad": "pump-fun", "t0": float(f["t"]), "pool": f["made"][0]["bonding_curve"], "quote": None, "listed_by_call": f["call"], "day": d})
    df = pd.DataFrame(rows, columns=["token", "launchpad", "t0", "pool", "quote", "listed_by_call", "day"])
    df = df.drop_duplicates("token", keep="first")
    df["stratum_size"] = [listing["days"][d]["created"] for d in df["day"]]
    df["weight"] = [listing["days"][d]["created"] / resolved_by_day[d] for d in df["day"]]
    info = {
        "windows": listing["windows"],
        "launches": int(sum(day["created"] for day in listing["days"].values())),
        "failed_transactions": int(sum(day["failed"] for day in listing["days"].values())),
        "sampled": len(wanted),
        "resolved": int(len(df)),
        "problems": {k: v for k, v in problems.items() if v},
        "days": [{"day": _iso(d * DAY)[:10], "created": day["created"], "sampled": len(day["sampled"]), "resolved": resolved_by_day.get(d, 0)} for d, day in sorted(listing["days"].items())],
    }
    return df.drop(columns=["day"]).sort_values("token", kind="mergesort").reset_index(drop=True), info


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
            balances, dex_of, quote_of = {}, {}, {}
            for ref in (tok.get("relationships", {}).get("top_pools", {}) or {}).get("data", []):
                pool = pools.get(ref["id"])
                if not pool:
                    continue
                pa_, rel = pool["attributes"], pool.get("relationships", {})
                dex_of[ref["id"].split("_", 1)[1]] = (rel.get("dex", {}).get("data") or {}).get("id")
                base = (rel.get("base_token", {}).get("data") or {}).get("id", "").split("_", 1)[-1]
                other = (rel.get("quote_token", {}).get("data") or {}).get("id", "").split("_", 1)[-1]
                quote_of[ref["id"].split("_", 1)[1]] = other if base == a["address"] else base
                side = "quote_token_balance" if base == a["address"] else "base_token_balance"
                if pa_.get(side) not in (None, ""):
                    balances[ref["id"].split("_", 1)[1]] = float(pa_[side])
            lp = a.get("launchpad_details") or {}
            latest[a["address"]] = {
                "at": at,
                "call": call_id,
                "last_trade": float(a["last_trade_timestamp"]) if a.get("last_trade_timestamp") else None,
                "completed": bool(lp.get("completed")),
                "volume_h24": float((a.get("volume_usd") or {}).get("h24") or 0.0),
                # the API's own total for the token's pools, both sides and whatever a curve reports: not used for any
                # outcome, kept to set the obvious recipe beside ours (report.obvious_recipe)
                "reserve_usd": float(a["total_reserve_in_usd"]) if a.get("total_reserve_in_usd") not in (None, "") else None,
                "completed_at": parse_ts(lp["completed_at"]) if lp.get("completed_at") else None,
                "destination_pool": lp.get("migrated_destination_pool_address"),
                "end_balances": balances,
                "pools": dex_of,
                "quote_of": quote_of,
            }
    return latest


def parse_pool_balances(raw_root, until: float | None = None) -> dict[str, dict]:
    """Quote-side balance of the pools asked for one by one: the latest answer per token and pool."""
    latest: dict[tuple[str, str], tuple[float, float, str]] = {}
    for meta, body, call_id, at in _raw(raw_root, "pools_multi", until):
        if meta.get("stage") != "pools":
            continue
        token = meta["token"]
        for row in json.loads(body).get("data", []):
            a, rel = row["attributes"], row.get("relationships", {})
            base = (rel.get("base_token", {}).get("data") or {}).get("id", "").split("_", 1)[-1]
            side = "quote_token_balance" if base == token else "base_token_balance"
            if a.get(side) in (None, ""):
                continue
            key = (token, a["address"])
            if key not in latest or latest[key][0] < at:
                latest[key] = (at, float(a[side]), call_id)
    out: dict[str, dict] = {}
    for (token, pool), (_, units, call_id) in sorted(latest.items()):
        entry = out.setdefault(token, {"balances": {}, "calls": set()})
        entry["balances"][pool] = units
        entry["calls"].add(call_id)
    return out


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
    requests: dict[tuple, dict] = {}          # (token, from, to) -> page -> (fetched at, ended the request, oldest row)
    traded_pools: dict[str, dict] = {}        # token -> pool -> dex, from its stored trade rows

    def emit(token: str, f: Flow | None, call: str) -> None:
        if f is None:
            return
        b = zlib.crc32(token.encode()) % BUCKETS
        pending[b].append({"token": token, **{k: getattr(f, k) for k in ("t", "kind", "pool", "dex", "quote", "dq", "price", "anomalous", "tx", "row_id")}, "call": call})
        if len(pending[b]) >= 50_000:
            writers[b].write_table(pa.Table.from_pylist(pending[b], schema=_FLOW_SCHEMA))
            pending[b].clear()

    # Only what a pull stored. Probe calls stored rows of the same kinds with other notes (no time
    # span); they are evidence of nothing a pull covered.
    for meta, body, call, at in _raw(raw_root, "token_trades_range", until):
        token = meta.get("token")
        if meta.get("stage") != "trades" or token not in wanted:
            continue
        d = json.loads(body)
        oldest = None
        for row in d.get("data", []):
            f = trade_flow(row, token, quotes)
            emit(token, f, call)
            if f is not None:
                traded_pools.setdefault(token, {})[f.pool] = f.dex
            t = parse_ts(row["attributes"]["block_timestamp"])
            oldest = t if oldest is None or t < oldest else oldest
        pages = requests.setdefault((token, meta["from"], meta["to"]), {})
        if meta["page"] not in pages or at >= pages[meta["page"]][0]:
            pages[meta["page"]] = (at, not (d.get("meta") or {}).get("next_cursor"), oldest)
    for meta, body, call, at in _raw(raw_root, "liquidity_events", until):
        token = meta.get("token")
        if meta.get("stage") != "lp" or token not in wanted:
            continue
        for row in json.loads(body).get("data", []):
            emit(token, liquidity_flow(row, meta["pool"], token, quotes), call)
    for b in range(BUCKETS):
        if pending[b]:
            writers[b].write_table(pa.Table.from_pylist(pending[b], schema=_FLOW_SCHEMA))
        writers[b].close()
    # What a pull asked for after the trades, answered or not: liquidity events for each pool that has
    # them, and the balance of each pool its status did not report. A pull stopped part way (a round
    # out of credits) leaves a token with its trades stored and some of these never asked for.
    lp_asked: set[tuple] = set()
    balance_asked: set[tuple] = set()
    for kind, stage in (("liquidity_events", "lp"), ("pools_multi", "pools")):
        for part in iter_parts(raw_root, kind=kind):
            t = pq.read_table(part, columns=["fetched_at", "meta"])
            for at, meta in zip(t.column("fetched_at").to_pylist(), t.column("meta").to_pylist()):
                if until is not None and at.timestamp() > until:
                    continue
                m = json.loads(meta)
                if m.get("stage") != stage or m.get("token") not in wanted:
                    continue
                if stage == "lp":
                    lp_asked.add((m["token"], m["pool"]))
                else:
                    balance_asked.update((m["token"], pool) for pool in m.get("pools", []))
    # A request is complete when its last page (by page number, latest fetch) has no next cursor:
    # it covers its whole span. One that did not get that far (the page limit was reached, or the
    # server gave up part way) still covers something. Rows come newest first, so its pages reach
    # from the end of the span down to the oldest row among them, provided none is missing.
    covered: dict[str, list] = {}
    unfinished: set[str] = set()
    for (token, lo, hi), pages in requests.items():
        last = max(pages)
        if pages[last][1]:
            covered.setdefault(token, []).append((lo, hi))
            continue
        unfinished.add(token)
        reach = [p[2] for p in pages.values()]
        if sorted(pages) == list(range(1, last + 1)) and None not in reach:
            covered.setdefault(token, []).append((min(reach), hi))
    return paths, {"covered": covered, "unfinished": unfinished, "asked": {token for token, _, _ in requests},
                   "traded_pools": traded_pools, "lp_asked": lp_asked, "balance_asked": balance_asked}


PANEL_AGES = (600, 3600, 21_600, 86_400, 259_200)   # the ages at which check (g) reads curves on-chain


def _units_at(path: list, t: float) -> float:
    """Quote units on the curve at time t, from the rebuilt path (zero before the first row)."""
    units = 0.0
    for when, u in path:
        if when > t:
            break
        units = u
    return units


def _covers(spans: list, t0: float, until: float) -> bool:
    """Do the pulled trade windows run from launch to `until` without a hole?"""
    spans = sorted(spans)
    if not spans or spans[0][0] > t0 or max(hi for _, hi in spans) < until - 1:
        return False
    reach = spans[0][1]
    for lo, hi in spans[1:]:
        if lo > reach:
            return False
        reach = max(reach, hi)
    return True


def build(raw_root: str | Path, plan: Plan, quotes: dict, work: str | Path, cohort: str = "listed") -> tuple[pd.DataFrame, dict]:
    """Token outcome table for every sensitivity cell, from stored rows only.

    `cohort`: "listed" for the launches CoinGecko's pool list carried, by
    launchpad; "created" for pump.fun launches taken from the chain.
    """
    if plan.snapshot is None:
        raise ValueError("the plan has no snapshot time: freeze the run first")
    work = Path(work)
    created_info = None
    if cohort == "created":
        sample, created_info = parse_created(raw_root, plan)
        launched = {"pump-fun": created_info["launches"]}
    else:
        listed = parse_cohort(raw_root, plan)
        sample = draw_sample(listed, plan.per_stratum, plan.seed)
        launched = {k: int(v) for k, v in listed["launchpad"].value_counts().items()}
    status = parse_status(raw_root, plan.raw_until)
    pool_balances = parse_pool_balances(raw_root, plan.raw_until)
    wanted = set(sample["token"])
    paths, cover = _bucket_flows(raw_root, work / "flows", quotes, wanted, plan.raw_until)
    meta_of = sample.set_index("token").to_dict("index")
    rows, rows_only, diag_tokens = [], [], []
    excluded: dict[str, str] = {}
    done: set[str] = set()

    def finish(token: str, flows: list[Flow], calls: set[str]) -> None:
        m, st = meta_of[token], status.get(token)
        done.add(token)
        if token in excluded:
            return
        if st is None:
            excluded[token] = "no status row"
            return
        # A token still on its launch pool is pulled to its reported last trade; one that has left it,
        # and every control token, right up to the snapshot. A token with no reported trade and no
        # sign of another pool has none to cover (it may still have deposits and withdrawals).
        full = plan.full_history or needs_full_history(st) or is_control(token)
        need = plan.snapshot if full else (min(plan.snapshot, st["last_trade"]) if st["last_trade"] is not None else None)
        if need is None and token not in cover["asked"]:
            # No reported trade is no reason to judge a token whose trades were never asked for.
            excluded[token] = "trade history was not pulled"
            return
        if need is not None and not _covers(cover["covered"].get(token, []), m["t0"], need):
            if token in cover["unfinished"]:
                excluded[token] = "trade pages cut off"
            else:
                excluded[token] = "trade history does not reach the snapshot" if full else "trade history does not reach the last reported trade"
            return
        # A pull stopped after the trades: a pool the token traded in whose liquidity events, or whose
        # balance (when the status did not report it), were never asked for.
        reported = (st.get("pools") or {})
        for pool, dex in sorted(cover["traded_pools"].get(token, {}).items()):
            if (dex in LP_EVENT_DEXES and (token, pool) not in cover["lp_asked"]) or (
                    pool not in reported and pool != m["pool"] and (token, pool) not in cover["balance_asked"]):
                excluded[token] = "pull stopped part way"
                return
        # Rows up to the moment the balances were reported are used to square the two; only what
        # happened up to the snapshot is then judged.
        flows = [f for f in flows if f.t <= max(plan.snapshot, st["at"])]
        asked = pool_balances.get(token) or {"balances": {}, "calls": set()}
        shape = {"curve_pool": m["pool"], "completed_at": st["completed_at"], "destination_pool": st["destination_pool"]}
        events, info = build_events(flows, end_balances={**asked["balances"], **st["end_balances"]}, **shape)
        events = [e for e in events if e.t <= plan.snapshot]
        # The same token judged from its rows alone, with nothing squared against the reported balances.
        alone = [e for e in build_events(flows, adjust=False, **shape)[0] if e.t <= plan.snapshot] if info["reconciled"] else events
        flows = [f for f in flows if f.t <= plan.snapshot]
        t0 = min([m["t0"]] + [e.t for e in events[:1]])
        quote = m["quote"] or (st.get("quote_of") or {}).get(m["pool"])
        reconciled_usd = sum(abs(r["usd"]) for r in info["reconciled"])
        observable = not info["lp_unobservable_pools"]
        rows.extend(outcome_rows(token, m["launchpad"], t0, events, plan.snapshot, weight=m["weight"], lp_observable=observable))
        rows_only.extend(outcome_rows(token, m["launchpad"], t0, alone, plan.snapshot, weight=m["weight"], lp_observable=observable, cells=[HEADLINE]))
        fees = [r for r in info["reconciled"] if r["kind"] == "fees"]
        diag_tokens.append(
            {
                "token": token, "launchpad": m["launchpad"], "t0": t0, "quote": quote, "quote_counts": quote in quotes,
                "trades": info["trades"], "lp_events": info["lp_events"], "non_quote_trades": info["non_quote_trades"],
                "migrated": info["migrated"], "migration_deposit_observed": info["migration_deposit_observed"],
                "unseen_inflow_usd": info["unseen_inflow_usd"], "gap_to_reported_usd": info.get("gap_to_reported_usd"),
                "final_liquidity_usd": info["final_liquidity_usd"], "lp_unobservable": bool(info["lp_unobservable_pools"]),
                "reconciled_usd": reconciled_usd, "unreconciled_pools": len(info["unreconciled_pools"]),
                # the same moment seen two ways: rebuilt from rows, and as the API reports each pool's balance
                "reported_liquidity_usd": info.get("reported_liquidity_usd"),
                "pools_without_reported_balance": len(info.get("pools_without_reported_balance", [])),
                "carried_usd_missing": info["curve_rows_after_completion_usd"], "destination_inferred": info["destination_inferred"],
                # what was squared with the reported balances, by kind
                "fees_usd": -sum(r["usd"] for r in fees), "curve_fee_share": info["fee_share"].get(m["pool"]),
                "opening_from_reported_usd": sum(r["usd"] for r in info["reconciled"] if r["kind"] == "unseen_deposit"),
                "unseen_withdrawal_usd": -sum(r["usd"] for r in info["reconciled"] if r["kind"] == "unseen_withdrawal"),
                "curve_volume_usd": info["curve_volume_usd"],
                "last_trade_reported": st["last_trade"], "last_trade_in_rows": max((f.t for f in flows if f.kind == SWAP), default=None),
                "reported_total_reserve_usd": st.get("reserve_usd"), "status_at": st["at"],
                "pool": m["pool"], "completed_at": st["completed_at"], "weight": float(m["weight"]),
                # the test of the last-trade rule: control tokens are pulled to the snapshot
                "control": is_control(token), "left_launch_pool": needs_full_history(st),
                "trades_after_reported_last": sum(1 for f in flows if f.kind == SWAP and (st["last_trade"] is None or f.t > st["last_trade"] + 60.0)),
                "curve_units_at_ages": [_units_at(info["curve_units"], t0 + age) for age in PANEL_AGES],
                "calls": sorted(calls | asked["calls"] | {st["call"], m["listed_by_call"]}),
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
        "cohort": cohort,
        "full_history": bool(plan.full_history),
        "cohort_tokens": int(sum(launched.values())),
        "sampled_tokens": int(len(sample)),
        "analysed_tokens": int(len(diag_tokens)),
        "weight_sampled": float(sample["weight"].sum()) if len(sample) else 0.0,
        "weight_analysed": float(sum(d["weight"] for d in diag_tokens)),
        "excluded": {reason: int(n) for reason, n in pd.Series(list(excluded.values())).value_counts().items()} if excluded else {},
        "cohort_by_launchpad": launched,
        "listing_coverage": _coverage_share(raw_root, plan) if cohort == "listed" else None,
        "chain_listing": created_info,
        "sample_by_launchpad": {k: int(v) for k, v in sample["launchpad"].value_counts().items()},
        "strata": [
            {"launchpad": pad, "day": _iso(d * DAY)[:10], "launched": int(g["stratum_size"].iloc[0]), "sampled": int(len(g))}
            for (pad, d), g in sample.groupby([sample["launchpad"], (sample["t0"] // DAY).astype(int)], sort=True)
        ],
        "tokens": pd.DataFrame(diag_tokens),
        "rows_only": pd.DataFrame(rows_only),
    }
    return tokens, diag
