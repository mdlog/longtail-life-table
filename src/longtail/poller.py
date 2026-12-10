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
    cg: CoinGecko,
    work_dir: str | Path,
    network: str = "solana",
    interval: float = 60.0,
    max_pages: int = 4,
    max_cycles: int | None = None,
    sleep=time.sleep,
) -> None:
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    seen_path = work / "seen_pools.json"
    cycles_path = work / "cycles.jsonl"
    seen = SeenSet.load(seen_path)

    stop = {"now": False}

    def _stop(*_):
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    cycle = 0
    while not stop["now"] and (max_cycles is None or cycle < max_cycles):
        started = time.monotonic()
        cycle += 1
        try:
            summary = poll_cycle(cg, seen, network, max_pages, cycle)
        except Exception as e:  # keep recording through anything short of a kill
            summary = {"cycle": cycle, "at": utcnow().isoformat(), "crash": f"{type(e).__name__}: {e}"[:300]}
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
