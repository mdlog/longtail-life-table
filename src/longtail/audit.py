"""Checks (a) and (g): the CoinGecko record against the chain itself.

(a) For hours drawn at random from the launch windows, count pump.fun creations
    on-chain (successful transactions of the program's mint-authority address,
    which signs nothing but `create`) and compare with the pools CoinGecko
    lists for the same hours. A random sample of the on-chain creations is then
    looked up one by one among CoinGecko's pools.

(g) For every curve the on-chain panel has been re-reading, compare the quote
    units the chain reported at each age with the units rebuilt from CoinGecko
    trade rows at the same age.
"""

from __future__ import annotations

import base64
import json
import math
import random

import pandas as pd
import pyarrow.parquet as pq

from .chain import Rpc, count_signatures, get_transaction, pump_creations_in_tx, pump_mint_authority
from .pipeline import PANEL_AGES
from .probe import NATIVE_QUOTE, decode_bonding_curve
from .store import iter_parts

SOL_MINT = "So11111111111111111111111111111111111111112"


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """95% interval for a proportion."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def draw_hours(windows: list, k: int, seed: int) -> list[tuple[float, float]]:
    """k one-hour windows drawn at random, without replacement, from the listed launch windows."""
    hours = sorted({(float(s) + 3600.0 * i, float(s) + 3600.0 * (i + 1)) for s, e in windows for i in range(int((e - s) // 3600))})
    return sorted(random.Random(seed).sample(hours, min(k, len(hours))))


def coverage(rpc: Rpc, cohort: pd.DataFrame, hours: list, *, sample_tx: int = 20, seed: int = 20261210) -> dict:
    """On-chain pump.fun creations against CoinGecko's pump.fun pools, hour by hour."""
    pump = cohort[cohort["launchpad"] == "pump-fun"]
    listed_pools = set(pump["pool"])
    rng = random.Random(seed)
    rows, looked, found, missing = [], 0, 0, []
    for start, end in hours:
        w = count_signatures(rpc, pump_mint_authority(), int(start), int(end))
        listed = int(((pump["t0"] >= start) & (pump["t0"] < end)).sum())
        rows.append({"start": start, "end": end, "onchain_creations": w.succeeded, "onchain_failed": w.failed, "coingecko_pools": listed})
        for sig in rng.sample(w.signatures, min(sample_tx, len(w.signatures))):
            tx = get_transaction(rpc, sig)
            for c in (pump_creations_in_tx(tx) if tx else [])[:1]:
                looked += 1
                if c["bonding_curve"] in listed_pools:
                    found += 1
                else:
                    missing.append({"signature": sig, "mint": c["mint"], "bonding_curve": c["bonding_curve"]})
    onchain = sum(r["onchain_creations"] for r in rows)
    listed = sum(r["coingecko_pools"] for r in rows)
    lo, hi = wilson(found, looked)
    return {
        "hours": rows,
        "onchain_creations": onchain,
        "coingecko_pools": listed,
        "count_ratio": listed / onchain if onchain else None,
        "sampled_creations": looked,
        "sampled_found_in_coingecko": found,
        "sample_coverage": found / looked if looked else None,
        "sample_coverage_ci95": [lo, hi],
        "missing": missing,
    }


def panel_readings(raw_root) -> pd.DataFrame:
    """Every on-chain reading the panel stored: curve, age, quote units actually on the curve, complete flag."""
    out = []
    for age in PANEL_AGES:
        for part in iter_parts(raw_root, source="solana-rpc", kind=f"panel_age_{age}"):
            t = pq.read_table(part, columns=["fetched_at", "params", "body"])
            for at, params, body in zip(*(t.column(c).to_pylist() for c in t.column_names)):
                addresses = json.loads(params)["params"][0]
                values = (json.loads(body).get("result") or {}).get("value") or []
                for addr, v in zip(addresses, values):
                    if not v:
                        continue
                    try:
                        c = decode_bonding_curve(base64.b64decode(v["data"][0]))
                    except ValueError:
                        continue
                    sol = c["quote_mint"] in (None, NATIVE_QUOTE, SOL_MINT)
                    out.append({
                        "pool": addr, "age": age, "read_at": at.timestamp(), "complete": c["complete"],
                        "quote_mint": SOL_MINT if sol else c["quote_mint"],
                        "real_quote_raw": c["real_quote_reserves"],
                        "real_quote_units": c["real_quote_reserves"] / 1e9 if sol else None,   # other quote assets: decimals not known here
                    })
    return pd.DataFrame(out)


def panel_agreement(readings: pd.DataFrame, diag: pd.DataFrame, tolerance: float = 0.02) -> dict:
    """Chain units against units rebuilt from rows, for SOL-paired curves still on the curve at the reading."""
    d = diag.set_index("pool")
    rows = []
    for r in readings.itertuples():
        if r.pool not in d.index or r.real_quote_units is None or r.complete:
            continue
        m = d.loc[r.pool]
        rebuilt = float(m["curve_units_at_ages"][PANEL_AGES.index(r.age)])
        rows.append({"pool": r.pool, "age": r.age, "chain": r.real_quote_units, "rebuilt": rebuilt})
    cmp = pd.DataFrame(rows)
    if cmp.empty:
        return {"readings_compared": 0}
    diff = (cmp["rebuilt"] - cmp["chain"]).abs()
    close = diff <= (tolerance * cmp["chain"]).clip(lower=0.05)      # within 2%, or 0.05 SOL for small balances
    lo, hi = wilson(int(close.sum()), len(cmp))
    return {
        "readings_compared": int(len(cmp)),
        "curves_compared": int(cmp["pool"].nunique()),
        "within_tolerance": int(close.sum()),
        "agreement": float(close.mean()),
        "agreement_ci95": [lo, hi],
        "median_abs_diff_sol": float(diff.median()),
        "p95_abs_diff_sol": float(diff.quantile(0.95)),
        "by_age": {str(a): float(close[cmp["age"] == a].mean()) for a in sorted(cmp["age"].unique())},
        "worst": cmp.assign(diff=diff).sort_values("diff", ascending=False).head(10).to_dict("records"),
    }
