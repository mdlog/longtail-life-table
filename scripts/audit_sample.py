"""Check (b), second reading: which tokens are read from the Solana ledger, and what the tables say about them.

The first reading of check (b) drew 50 tokens at random. 46 of them had never
reached the floor, and the 26 whose liquidity sat in a DEX pool could not be
read. This draw is stratified by what the tables say happened, so that the
tokens the headline rests on are read: every token counted alive, tokens that
ended after having been alive (by cause), Meteora pools that never reached the
floor but had money move through them, migrated tokens, launchpads whose launch
times disagreed in the first reading, and the 28 tokens the first reading left
open. Within a stratum the draw is simple random, with a fixed seed.

Two files come out:

  sample   what a reader of the ledger is given: token, launchpad, the token's
           pool addresses, and the moments at which to read them. Nothing of
           what the tables conclude.
  claims   what the tables say about the same tokens. Not shown to a reader;
           used afterwards to compare.

    uv run python scripts/audit_sample.py --tables data/work/tables --out-sample checks/6b_audit_sample.json --out-claims checks/6b_audit_claims.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from longtail import pipeline  # noqa: E402
from longtail.analysis import HEADLINE  # noqa: E402

DAY = 86_400.0
SEED = 20261213


def take(rng, tokens, k: int) -> list[str]:
    tokens = sorted(tokens)
    if len(tokens) <= k:
        return tokens
    return sorted(rng.choice(tokens, size=k, replace=False).tolist())


def headline(tokens: pd.DataFrame, floor: float | None = None) -> pd.DataFrame:
    f, w, a = HEADLINE
    h = tokens[(tokens["floor_usd"] == (floor or f)) & (tokens["silence_h"] == w) & (tokens["anomalous_included"] == a)]
    return h.set_index("token")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tables", required=True)
    ap.add_argument("--raw", default="data/raw")
    ap.add_argument("--plan", default="snapshot/plan.json")
    ap.add_argument("--progress", default="data/work/progress.jsonl")
    ap.add_argument("--first-reading", default="checks/6b_handcheck.json")
    ap.add_argument("--out-sample", required=True)
    ap.add_argument("--out-claims", required=True)
    a = ap.parse_args()

    plan = pipeline.Plan.load(a.plan)
    T = Path(a.tables)
    rng = np.random.default_rng(SEED)
    strata: dict[str, dict] = {}
    drawn: dict[tuple, str] = {}                      # (cohort, token) -> the first stratum that drew it

    def add(name: str, cohort: str, what: str, pool, k: int | None) -> None:
        pool = sorted(t for t in pool if (cohort, t) not in drawn)
        got = pool if k is None else take(rng, pool, k)
        for t in got:
            drawn[(cohort, t)] = name
        strata[name] = {"cohort": cohort, "what": what, "tokens_in_stratum": len(pool), "drawn": len(got)}

    lt, ld = pd.read_parquet(T / "listed_tokens.parquet"), pd.read_parquet(T / "listed_diagnostics.parquet").set_index("token")
    h, low = headline(lt), headline(lt, 1_000.0)
    ever = h[h["ended"] & (h["duration_days"] > 0)]
    never = h[h["cause"] == "never_reached_floor"]
    first = json.loads(Path(a.first_reading).read_text())["tokens"]
    open_before = [r["token"] for r in first if any(r["checks"].get(c, {}).get("verdict") != "agree" for c in ("launch", "status", "end"))]

    add("alive", "listed", "counted alive at the snapshot: every one", h.index[~h["ended"]], None)
    if "alive_at_7d" in h and h["alive_at_7d"].notna().any():
        add("alive_at_7_days", "listed", "counted alive at 7 days of age: every one", h.index[h["alive_at_7d"] == True], None)  # noqa: E712
    for cause in ("liquidity_pulled", "sold_down", "trading_stopped", "liquidity_gone_unobserved"):
        add(f"ended_{cause}", "listed", f"ended after having been alive, cause: {cause}", ever.index[ever["cause"] == cause], 15)
    moved = [t for t in never.index if h.at[t, "launchpad"] == "meteora-dbc" and (
        low.at[t, "cause"] != "never_reached_floor" or ld.at[t, "unseen_withdrawal_usd"] > 0 or ld.at[t, "opening_from_reported_usd"] > 0)]
    add("meteora_dbc_funded_below_floor", "listed", "Meteora DBC, never at $5,000, but it held $1,000 or its balance was squared with the reported one", moved, 30)
    add("first_reading_left_open", "listed", "the 28 tokens the first reading could not read or disagreed on", [t for t in open_before if t in h.index], None)
    migrated = [t for t in h.index if bool(ld.at[t, "migrated"])]
    for pad in sorted({h.at[t, "launchpad"] for t in migrated}):
        add(f"migrated_{pad}", "listed", f"left its launch pool for a DEX pool, {pad}", [t for t in migrated if h.at[t, "launchpad"] == pad], 6)
    for pad in sorted(set(never["launchpad"])):
        add(f"never_reached_{pad}", "listed", f"never reached the floor, {pad}", never.index[never["launchpad"] == pad], 30 if pad == "pump-fun" else 6)

    ct, cd = pd.read_parquet(T / "created_tokens.parquet"), pd.read_parquet(T / "created_diagnostics.parquet").set_index("token")
    c = headline(ct)
    add("chain_alive", "created", "pump.fun launches taken from the chain: counted alive at the snapshot or at 7 days, every one",
        c.index[(~c["ended"]) | (c["alive_at_7d"] == True)], None)  # noqa: E712
    add("chain_ended_after_alive", "created", "pump.fun launches taken from the chain: ended after having been alive", c.index[c["ended"] & (c["duration_days"] > 0)], 15)
    add("chain_never_reached", "created", "pump.fun launches taken from the chain: never reached the floor", c.index[c["cause"] == "never_reached_floor"], 15)

    status = pipeline.parse_status(a.raw, plan.raw_until)
    latest: dict[str, dict] = {}
    for line in Path(a.progress).read_text().splitlines():
        if '"history_latest|' in line:
            d = json.loads(line)
            latest[d["task"].split("|")[1]] = d.get("pools", {})

    sample, claims = [], []
    for (cohort, token), stratum in sorted(drawn.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        row, diag = (h, ld) if cohort == "listed" else (c, cd)
        r, d = row.loc[token], diag.loc[token]
        pools = {**latest.get(token, {}), **((status.get(token) or {}).get("pools") or {})}
        pools.setdefault(d["pool"], r["launchpad"])
        end = float(r["t0"] + r["duration_days"] * DAY) if r["ended"] and r["duration_days"] > 0 else None
        seven = float(r["t0"] + 7 * DAY) if pd.notna(r["alive_at_7d"]) else None
        sample.append({
            "token": token, "cohort": cohort, "launchpad": r["launchpad"], "launch_pool": d["pool"],
            "pools": [{"address": p, "dex": dex} for p, dex in sorted(pools.items())],
            "read_at": sorted({float(plan.snapshot)} | ({end} if end else set()) | ({seven} if seven else set())),
        })
        claims.append({
            "token": token, "cohort": cohort, "stratum": stratum, "launchpad": r["launchpad"], "launch": float(r["t0"]),
            "ended": bool(r["ended"]), "end": end, "cause": r["cause"] if r["ended"] else None,
            "alive_at_7d": None if pd.isna(r["alive_at_7d"]) else bool(r["alive_at_7d"]), "seven_days": seven,
            "migrated": bool(d["migrated"]), "quote": d["quote"], "final_liquidity_usd": float(d["final_liquidity_usd"]),
            "sampling_weight": float(r["weight"]),
        })
    made = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    import hashlib

    used = sorted(Path(a.tables).glob("*_tokens.parquet")) + sorted(Path(a.tables).glob("*_diagnostics.parquet"))
    head = {"made_utc": made, "seed": SEED, "snapshot": float(plan.snapshot), "snapshot_utc": pipeline._iso(plan.snapshot), "definition": "F = $5,000, W = 24 hours, flagged trades left out",
            "drawn_from_tables_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in used}}
    Path(a.out_sample).write_text(json.dumps({**head, "tokens": sample}, indent=1) + "\n")
    Path(a.out_claims).write_text(json.dumps({**head, "strata": strata, "tokens": claims}, indent=1) + "\n")
    for name, s in strata.items():
        print(f"{s['drawn']:4d} of {s['tokens_in_stratum']:6d}  {name}")
    print(f"{len(sample)} tokens -> {a.out_sample}; claims -> {a.out_claims}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
