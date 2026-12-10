"""Check (c): compare the pipeline with the same shares computed on Dune.

    python scripts/dune_compare.py

Needs DUNE_API_KEY and DUNE_QUERY_ID in .env. The query is
checks/dune/6c_pump_survival.sql, saved in Dune with its start and end dates set
to the launch window. Writes checks/6c_dune.json and the register entry.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx
import pandas as pd

from longtail import checks
from longtail.cg import load_env_file

DAY = 86_400.0


def main() -> int:
    load_env_file()
    key, query = os.environ.get("DUNE_API_KEY"), os.environ.get("DUNE_QUERY_ID")
    if not key or not query:
        print("set DUNE_API_KEY and DUNE_QUERY_ID in .env", file=sys.stderr)
        return 2
    r = httpx.get(f"https://api.dune.com/api/v1/query/{query}/results", headers={"X-Dune-API-Key": key}, timeout=120)
    r.raise_for_status()
    dune = pd.DataFrame(r.json()["result"]["rows"])
    dune["day"] = dune["launch_day"].str[:10]

    data = Path(os.environ.get("LONGTAIL_DATA", "data")) / "work"
    t = pd.read_parquet(data / "tokens.parquet")
    d = pd.read_parquet(data / "token_diagnostics.parquet")
    if "cohort" in t:
        # every pump.fun launch, as counted on Solana: the cohort Dune's tables can be asked about
        t, d = t[t.cohort == "created"].drop(columns=["cohort"]), d[d.cohort == "created"]
    d = d[["token", "quote"]]
    t = t[(t.floor_usd == 5000) & (t.silence_h == 24) & ~t.anomalous_included & (t.launchpad == "pump-fun")].merge(d, on="token")
    t = t[(t.quote == "So11111111111111111111111111111111111111112") & t.alive_at_7d.notna()]
    t["day"] = pd.to_datetime(t.t0, unit="s", utc=True).dt.strftime("%Y-%m-%d")
    # the pipeline's version of the same two shares, weighted back to all launches
    never = (t.ended & (t.duration_days == 0)) | ((t.cause == "never_reached_floor") & t.ended)
    ours = t.assign(never=never.astype(float), alive7=t.alive_at_7d.astype(float)).groupby("day").apply(
        lambda g: pd.Series({"tokens": g.weight.sum(), "never": (g.never * g.weight).sum() / g.weight.sum(), "alive7": (g.alive7 * g.weight).sum() / g.weight.sum()}), include_groups=False
    )
    both = ours.join(dune.set_index("day")[["tokens", "never_reached_5k_in_7d", "alive_on_day_7"]], rsuffix="_dune", how="inner")
    if both.empty:
        print("no launch day in common", file=sys.stderr)
        return 1
    w = both["tokens_dune"]
    res = {
        "days_compared": int(len(both)),
        "tokens_dune": int(w.sum()),
        "tokens_pipeline_weighted": float(both["tokens"].sum()),
        "alive_on_day_7": {"pipeline": float((both.alive7 * w).sum() / w.sum()), "dune": float((both.alive_on_day_7 * w).sum() / w.sum())},
        "never_reached_floor": {"pipeline": float((both.never * w).sum() / w.sum()), "dune": float((both.never_reached_5k_in_7d * w).sum() / w.sum())},
        "by_day": both.reset_index().to_dict("records"),
    }
    Path("checks/6c_dune.json").write_text(json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
    a, n = res["alive_on_day_7"], res["never_reached_floor"]
    gap = abs(a["pipeline"] - a["dune"])
    checks.record(
        "c", "passed" if gap <= max(0.005, 0.2 * a["dune"]) else "failed",
        f"pump.fun tokens paired with SOL, {res['days_compared']} launch days, {res['tokens_dune']:,} tokens on Dune. Alive on day 7: {a['pipeline']:.2%} here, {a['dune']:.2%} from Dune's decoded program events. "
        f"Never reached $5,000 in 7 days: {n['pipeline']:.1%} here, {n['dune']:.1%} on Dune. Launch counts: {res['tokens_pipeline_weighted']:,.0f} here against {res['tokens_dune']:,} on Dune.",
        numbers={k: res[k] for k in ("days_compared", "tokens_dune", "alive_on_day_7", "never_reached_floor")}, evidence="checks/6c_dune.json",
    )
    print(json.dumps(checks.load()["c"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
