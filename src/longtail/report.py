"""Build, write and compare the published results file."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import analysis, pipeline
from .adapters import load_quote_assets

RESULTS = "results/results.json"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit_summary(diag: dict, quotes: dict) -> dict:
    """What the build could not reconcile, in numbers. Published as is."""
    d: pd.DataFrame = diag["tokens"]
    out = {k: diag[k] for k in ("cohort_tokens", "sampled_tokens", "analysed_tokens", "excluded", "cohort_by_launchpad", "sample_by_launchpad", "strata")}
    if d.empty:
        return out
    gap = d["gap_to_reported_usd"].dropna().abs()
    both = d.dropna(subset=["last_trade_reported", "last_trade_in_rows"])
    out.update(
        {
            "trade_rows": int(d["trades"].sum()),
            "liquidity_event_rows": int(d["lp_events"].sum()),
            "tokens_with_no_trade_rows": int((d["trades"] == 0).sum()),
            "launch_pool_quote_assets": {
                "counted": {quotes.get(q, q): int(n) for q, n in d[d["quote_counts"]]["quote"].value_counts().items()},
                "not_counted_tokens": int((~d["quote_counts"]).sum()),
                "not_counted_top": {q: int(n) for q, n in d[~d["quote_counts"]]["quote"].value_counts().head(8).items()},
            },
            "migrated_tokens": int(d["migrated"].sum()),
            "migration_deposit_row_present": int((d["migration_deposit_observed"] == True).sum()),  # noqa: E712
            "tokens_with_pools_lacking_liquidity_rows": int(d["lp_unobservable"].sum()),
            "tokens_reconciled_with_reported_balance": int((d["reconciled_usd"] > 0).sum()),
            "tokens_with_pools_not_in_status": int((d["unreconciled_pools"] > 0).sum()),
            "tokens_with_unseen_inflow_over_100_usd": int((d["unseen_inflow_usd"] > 100).sum()),
            "gap_to_reported_balance_usd": {
                "tokens_compared": int(len(gap)),
                "median": float(gap.median()) if len(gap) else None,
                "p90": float(gap.quantile(0.9)) if len(gap) else None,
                "p99": float(gap.quantile(0.99)) if len(gap) else None,
                "share_over_500": float((gap > 500).mean()) if len(gap) else None,
            },
            "last_trade_time_rows_vs_status": {
                "tokens_compared": int(len(both)),
                "share_within_60s": float(((both["last_trade_reported"] - both["last_trade_in_rows"]).abs() <= 60).mean()) if len(both) else None,
            },
        }
    )
    return out


def build_results(raw_root, plan_path, work, quotes_path="config/quote_assets.json", manifest_path="snapshot/raw_manifest.json", n_boot: int = 2000) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    plan = pipeline.Plan.load(plan_path)
    quotes = load_quote_assets(quotes_path)
    tokens, diag = pipeline.build(raw_root, plan, quotes, work)
    meta = {
        "snapshot_utc": _iso(plan.snapshot),
        "cutoff_headline_utc": _iso(plan.snapshot - 86_400),
        "plan": {"launchpads": plan.launchpads, "windows_utc": [[_iso(a), _iso(b)] for a, b in plan.windows], "per_stratum": plan.per_stratum, "seed": plan.seed},
        "quote_assets": sorted(quotes.values()),
        "raw_manifest_sha256": hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest() if Path(manifest_path).exists() else None,
    }
    result = analysis.analyse(tokens, meta, n_boot=n_boot)
    result["audit"] = analysis.round_floats(audit_summary(diag, quotes))
    return result, tokens, diag["tokens"]


def write_results(result: dict, path: str | Path = RESULTS) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")


def differences(a, b, path: str = "", limit: int = 40) -> list[str]:
    """Every place two results differ. Numbers must match exactly as published (six decimals)."""
    out: list[str] = []

    def walk(x, y, p):
        if len(out) >= limit:
            return
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y)):
                if k not in x or k not in y:
                    out.append(f"{p}/{k}: only in {'rebuilt' if k in y else 'committed'}")
                else:
                    walk(x[k], y[k], f"{p}/{k}")
        elif isinstance(x, list) and isinstance(y, list):
            if len(x) != len(y):
                out.append(f"{p}: length {len(x)} != {len(y)}")
            else:
                for i, (u, v) in enumerate(zip(x, y)):
                    walk(u, v, f"{p}[{i}]")
        elif x != y:
            out.append(f"{p}: committed {x!r} != rebuilt {y!r}")

    walk(a, b, path)
    return out
