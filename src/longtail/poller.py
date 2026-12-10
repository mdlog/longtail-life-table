"""Stopgap recorder: poll the new-pools list until the WebSocket stream is available.

The OnchainNewToken stream needs an Analyst key. Until one is set, this polls
`/onchain/networks/{network}/new_pools`, which works without a key, so that
launches happening now are not lost.

It is not a complete record and does not pretend to be. The list is served from
a 60-second shared cache, 20 pools to a page, and the keyless rate limit allows
about five calls a minute, so some pools can pass through unseen. Each cycle
therefore writes down whether it reached pools it had already seen (no gap) or
ran out of pages first (possible gap), and the completeness of this record is
measured later against the full list for the same period.
"""

from __future__ import annotations

import json
import signal
import time
from collections import OrderedDict
from pathlib import Path

from .cg import CoinGecko
from .store import RawStore, utcnow


class SeenSet:
    """Bounded, ordered set of pool addresses already recorded."""

    def __init__(self, maxlen: int = 20000):
        self.maxlen = maxlen
        self._d: OrderedDict[str, None] = OrderedDict()

    def __contains__(self, k: str) -> bool:
        return k in self._d

    def add(self, k: str) -> None:
        self._d[k] = None
        self._d.move_to_end(k)
        while len(self._d) > self.maxlen:
            self._d.popitem(last=False)

    def __len__(self) -> int:
        return len(self._d)

    def dump(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(list(self._d.keys())))
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path, maxlen: int = 20000) -> "SeenSet":
        s = cls(maxlen)
        if path.exists():
            for k in json.loads(path.read_text()):
                s.add(k)
        return s


def poll_cycle(cg: CoinGecko, seen: SeenSet, network: str, max_pages: int, cycle: int) -> dict:
    """Fetch pages newest-first until a page contains a pool already seen."""
    summary = {
        "cycle": cycle,
        "at": utcnow().isoformat(),
        "pages": 0,
        "new": 0,
        "reached_seen": False,
        "first_cycle": len(seen) == 0,
        "errors": [],
    }
    for page in range(1, max_pages + 1):
        r = cg.get(
            f"/onchain/networks/{network}/new_pools",
            {"include": "base_token,quote_token,dex", "page": page},
            kind="new_pools",
            meta={"cycle": cycle, "page": page},
            max_retries=0,  # a missed page is retried by the next cycle, not by burning rate limit
        )
        if not r.ok:
            summary["errors"].append({"page": page, "status": r.status})
            break
        summary["pages"] += 1
        addresses = [p["attributes"]["address"] for p in r.json().get("data", [])]
        known = [a for a in addresses if a in seen]
        for a in addresses:
            if a not in seen:
                summary["new"] += 1
            seen.add(a)
        if known:
            summary["reached_seen"] = True
            break
    # A cycle that neither reached known pools nor was the first one may have a gap.
    summary["possible_gap"] = not summary["reached_seen"] and not summary["first_cycle"]
    return summary


def run(
    store: RawStore,
    make_client,
    work_dir: str | Path,
    network: str = "solana",
    interval: float = 20.0,
    max_pages: int | None = None,
    max_cycles: int | None = None,
    env_file: str | Path = ".env",
    sleep=time.sleep,
) -> None:
    """Poll until stopped. `make_client()` builds the API client from the environment.

    The client is rebuilt whenever the env file changes, so a key added while
    this is running takes effect on the next cycle without a restart.
    """
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    seen_path = work / "seen_pools.json"
    cycles_path = work / "cycles.jsonl"
    seen = SeenSet.load(seen_path)
    env_file = Path(env_file)

    stop = {"now": False}

    def _stop(*_):
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    def env_stamp():
        return env_file.stat().st_mtime if env_file.exists() else None

    cg = make_client()
    stamp = env_stamp()
    cycle = 0
    while not stop["now"] and (max_cycles is None or cycle < max_cycles):
        started = time.monotonic()
        cycle += 1
        if env_stamp() != stamp:
            stamp = env_stamp()
            cg.close()
            cg = make_client()
        # Without a key the API serves page 1 only, so more pages would just burn the rate limit.
        pages = max_pages or (1 if cg.tier == "keyless" else 2)
        try:
            summary = poll_cycle(cg, seen, network, pages, cycle)
        except Exception as e:  # keep recording through anything short of a kill
            summary = {"cycle": cycle, "at": utcnow().isoformat(), "crash": f"{type(e).__name__}: {e}"[:300]}
        summary["tier"] = cg.tier
        with open(cycles_path, "a") as f:
            f.write(json.dumps(summary, sort_keys=True) + "\n")
        # The store flushes itself on a timer. Consecutive polls often return the same
        # cached page; writing them into one part file lets them compress to almost nothing.
        seen.dump(seen_path)
        remaining = interval - (time.monotonic() - started)
        while remaining > 0 and not stop["now"]:
            step = min(1.0, remaining)
            sleep(step)
            remaining -= step
    store.flush()
