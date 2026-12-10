"""On-chain panel: re-read each recorded pump.fun curve at fixed ages.

A check, not a source. The published numbers come from CoinGecko rows; this
panel records what the chain itself says about the same tokens at 10 minutes,
1 hour, 6 hours, 24 hours and 72 hours after launch, so the pipeline's "alive"
and "never reached the floor" calls can be compared with on-chain reserves for
thousands of tokens instead of a hand-checked fifty.

Each reading is one `getMultipleAccounts` call for up to 100 curve accounts,
stored unchanged. The account's `real_quote_reserves` field is the money on the
curve and `complete` says whether it has graduated (see probe.decode_bonding_curve).
"""

from __future__ import annotations

import json
import signal
import time
from datetime import datetime
from pathlib import Path

from .chain import Rpc
from .store import RawStore, iter_parts, utcnow

AGES = (600, 3600, 21_600, 86_400, 259_200)
SLACK = 0.25  # a reading counts for an age if taken within 25% of that age after it


def _created_ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def ingest_new_pools(raw_root: Path, state: dict) -> int:
    """Add pump.fun pools from new-pools list responses not yet read."""
    import pyarrow.parquet as pq

    added = 0
    done = set(state.setdefault("parts_done", []))
    for part in iter_parts(raw_root, kind="new_pools"):
        key = part.relative_to(raw_root).as_posix()
        if key in done:
            continue
        t = pq.read_table(part, columns=["status", "body"])
        for status, body in zip(t.column("status").to_pylist(), t.column("body").to_pylist()):
            if status != 200:
                continue
            for p in json.loads(body).get("data", []):
                if p["relationships"]["dex"]["data"]["id"] != "pump-fun":
                    continue
                addr = p["attributes"]["address"]
                if addr not in state["pools"]:
                    state["pools"][addr] = {"created": _created_ts(p["attributes"]["pool_created_at"]), "done": []}
                    added += 1
        state["parts_done"].append(key)
    return added


def due_readings(state: dict, now: float) -> dict[int, list[str]]:
    """Pools owed a reading, by age. Readings whose window has passed are marked missed."""
    due: dict[int, list[str]] = {}
    for addr, p in state["pools"].items():
        for age in AGES:
            if age in p["done"]:
                continue
            target = p["created"] + age
            if now < target:
                break
            if now > target + SLACK * age:
                p["done"].append(age)                      # too late for this age: skip it for good
                p.setdefault("missed", []).append(age)
                continue
            due.setdefault(age, []).append(addr)
    return due


def read_batch(rpc: Rpc, addresses: list[str], age: int) -> None:
    rpc.call(
        "getMultipleAccounts",
        [addresses, {"encoding": "base64", "commitment": "confirmed"}],
        kind=f"panel_age_{age}",
    )


def run(store: RawStore, rpc: Rpc, raw_root: str | Path, work_dir: str | Path, interval: float = 60.0, max_cycles: int | None = None, sleep=time.sleep, clock=time.time) -> None:
    raw_root, work = Path(raw_root), Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    state_path, log_path = work / "state.json", work / "cycles.jsonl"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"pools": {}, "parts_done": []}

    stop = {"now": False}
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.update(now=True))

    cycle = 0
    while not stop["now"] and (max_cycles is None or cycle < max_cycles):
        cycle += 1
        started = time.monotonic()
        summary = {"at": utcnow().isoformat(), "cycle": cycle, "readings": {}, "errors": []}
        try:
            summary["pools_added"] = ingest_new_pools(raw_root, state)
            for age, addrs in sorted(due_readings(state, clock()).items()):
                for i in range(0, len(addrs), 100):
                    batch = addrs[i:i + 100]
                    try:
                        read_batch(rpc, batch, age)
                    except Exception as e:
                        summary["errors"].append(f"age {age}: {type(e).__name__}: {e}"[:200])
                        continue                           # not marked done: retried next cycle while in its window
                    for a in batch:
                        state["pools"][a]["done"].append(age)
                    summary["readings"][str(age)] = summary["readings"].get(str(age), 0) + len(batch)
        except Exception as e:
            summary["errors"].append(f"{type(e).__name__}: {e}"[:200])
        summary["pools_tracked"] = len(state["pools"])
        with open(log_path, "a") as f:
            f.write(json.dumps(summary, sort_keys=True) + "\n")
        store.flush()
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(state_path)
        remaining = interval - (time.monotonic() - started)
        while remaining > 0 and not stop["now"] and max_cycles is None:
            sleep(min(1.0, remaining))
            remaining -= 1.0
    store.flush()
