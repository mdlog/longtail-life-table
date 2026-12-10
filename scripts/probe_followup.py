"""Follow-up to the step-2 probe (probe/probe.json).

The first probe found that megafilter returned 1 pump.fun pool for a six-minute
window 30 days back in which the chain shows 131 creations. This script
measures what that means before any outcome data is pulled:

A. retention by age: megafilter against on-chain creation counts at 1 to 21 days;
B. what CoinGecko still holds for creations megafilter does not list
   (token lookup, pool lookup, trade rows), and what the chain says of them;
C. the same windows for the other launchpads (counts only: no on-chain baseline);
D. which pools megafilter does keep at 30 days.

    python scripts/probe_followup.py          # writes probe/probe_followup.json

Every response is stored in the raw store like any other call.
"""

from __future__ import annotations

import base64
import json
import time
from collections import Counter
from pathlib import Path

from longtail import probe
from longtail.chain import Rpc
from longtail.cli import _client_factory, _store

NET = "solana"
OUT = Path("probe/probe_followup.json")
OTHER_LAUNCHPADS = [
    "meteora-dbc", "raydium-launchlab", "letsbonk-fun", "boop-fun", "moonit", "moonshot", "bags-fm", "heaven", "token-mill",
    "virtuals-solana", "daos-fun", "wavebreak", "stonkfun", "memefun", "printr-v2", "zora", "clanker-solana", "easya-kickstart", "metadao",
]
DESTINATIONS = ["pumpswap", "meteora-damm-v2"]


def lookup_tokens(cg, mints: list[str], label: str) -> dict:
    out = {}
    for i in range(0, len(mints), 50):
        part = mints[i:i + 50]
        r = cg.get(
            f"/onchain/networks/{NET}/tokens/multi/{','.join(part)}",
            {"include": "top_pools", "include_composition": "true", "include_inactive_source": "true"},
            kind="tokens_multi", meta={"probe": label},
        )
        if not r.ok:
            out["_error"] = probe._err(r)
            continue
        for t in r.json().get("data", []):
            a = t["attributes"]
            out[a["address"]] = {
                "last_trade_timestamp": a.get("last_trade_timestamp"),
                "launchpad_details": a.get("launchpad_details"),
                "total_reserve_in_usd": a.get("total_reserve_in_usd"),
                "top_pools": [x["id"].split("_", 1)[-1] for x in ((t.get("relationships") or {}).get("top_pools") or {}).get("data", [])],
            }
    return out


def lookup_pools(cg, pools: list[str], label: str) -> dict:
    out = {}
    for i in range(0, len(pools), 30):
        part = pools[i:i + 30]
        r = cg.get(f"/onchain/networks/{NET}/pools/multi/{','.join(part)}", {"include": "dex"}, kind="pools_multi", meta={"probe": label})
        if not r.ok:
            out["_error"] = probe._err(r)
            continue
        for p in r.json().get("data", []):
            a = p["attributes"]
            out[a["address"]] = {"created": a.get("pool_created_at"), "reserve_in_usd": a.get("reserve_in_usd"), "h24": (a.get("transactions") or {}).get("h24")}
    return out


def curve_states(rpc: Rpc, curves: list[str]) -> dict:
    out = {}
    for i in range(0, len(curves), 100):
        part = curves[i:i + 100]
        res = rpc.call("getMultipleAccounts", [part, {"encoding": "base64", "commitment": "confirmed"}], kind="probe_curves") or {}
        for addr, v in zip(part, res.get("value") or []):
            if not v:
                out[addr] = {"exists": False}
                continue
            try:
                c = probe.decode_bonding_curve(base64.b64decode(v["data"][0]))
                out[addr] = {"exists": True, "complete": c["complete"], "real_quote_raw": c["real_quote_reserves"], "quote_mint": c["quote_mint"]}
            except ValueError as err:
                out[addr] = {"exists": True, "undecodable": str(err)[:80]}
    return out


def first_trades(cg, mint: str, t_from: float, t_to: float, label: str) -> dict:
    r = cg.get(
        f"/onchain/networks/{NET}/tokens/{mint}/trades/range",
        {"from": int(t_from), "to": int(t_to), "per_page": 300, "include_anomalous": "true"},
        kind="token_trades_range", meta={"probe": label, "token": mint},
    )
    if not r.ok:
        return probe._err(r)
    d = r.json()
    rows = d.get("data", [])
    times = sorted(x["attributes"]["block_timestamp"] for x in rows)
    return {"status": 200, "rows": len(rows), "has_next": bool((d.get("meta") or {}).get("next_cursor")), "first": times[0] if times else None, "last": times[-1] if times else None}


def main() -> int:
    store = _store()
    cg = _client_factory(store)()
    rpc = Rpc(store, per_second=3.0)
    first = json.loads(Path("probe/probe.json").read_text())
    # a run that stopped part-way is continued: sections already written are kept
    out: dict = json.loads(OUT.read_text()) if OUT.exists() else {"started_at": probe._iso(time.time())}

    def save():
        out["credits_used_so_far"] = cg.budget.credits if cg.budget else None
        OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=str) + "\n")

    try:
        # A. retention by age, pump.fun, six-minute windows
        out.setdefault("retention_pump_fun", {})
        for days in (1, 2, 3, 5, 10, 14, 21):
            if f"{days}d" in out["retention_pump_fun"]:
                continue
            h = days * 24.0
            w = probe.megafilter_window(cg, "pump-fun", h, h + 0.1, max_pages=20, label=f"retention_{days}d")
            c = probe.compare_with_chain(rpc, w, sample=10)
            out["retention_pump_fun"][f"{days}d"] = {
                "megafilter_pools": w["distinct_pools"], "zero_trades_24h": w["zero_trades_24h"], "stop": w["stop_reason"],
                "onchain_creations": c["onchain_creations"], "megafilter_in_same_window": c["megafilter_pump_fun_pools_in_window"],
                "count_ratio": c["count_ratio"], "sampled": c["sampled"], "sample_found": c["sample_found_in_megafilter"],
            }
            save()

        # B. creations megafilter does not list: what CoinGecko and the chain say of them
        out.setdefault("not_listed", {})
        now = time.time()
        for label in ("fresh_1h", "age_7d", "age_30d"):
            if label in out["not_listed"]:
                continue
            sec = first["megafilter"][label]
            rows = sec["chain"]["sample_missing"]
            mints, curves = [r["mint"] for r in rows], [r["bonding_curve"] for r in rows]
            start = probe._parse_ts(sec["nominal_window"][0])
            tok = lookup_tokens(cg, mints, f"not_listed_{label}")
            pol = lookup_pools(cg, curves, f"not_listed_{label}")
            chain = curve_states(rpc, curves)
            known = [m for m in mints if m in tok]
            trades = {m: first_trades(cg, m, start - 600, min(now, start + 30 * 86400 - 700), f"not_listed_{label}") for m in (known[:4] + [m for m in mints if m not in tok][:2])}
            out["not_listed"][label] = {
                "creations_not_in_megafilter": len(rows),
                "token_lookup_returned": len(known),
                "token_lookup_with_last_trade": sum(1 for m in known if tok[m]["last_trade_timestamp"]),
                "token_lookup_with_pools": sum(1 for m in known if tok[m]["top_pools"]),
                "pool_lookup_returned": sum(1 for c in curves if c in pol),
                "chain_curve_exists": sum(1 for c in curves if chain.get(c, {}).get("exists")),
                "chain_curve_complete": sum(1 for c in curves if chain.get(c, {}).get("complete")),
                "chain_curve_real_reserves_zero_or_dust": sum(1 for c in curves if chain.get(c, {}).get("exists") and (chain[c].get("real_quote_raw") or 0) < 1_000_000),
                "chain_quote_mints": dict(Counter(str(chain.get(c, {}).get("quote_mint")) for c in curves)),
                "mint_suffix_pump": sum(1 for m in mints if m.endswith("pump")),
                "trades": trades,
                "examples": [{"mint": m, "token": tok.get(m), "pool": pol.get(c), "chain": chain.get(c)} for m, c in list(zip(mints, curves))[:6]],
            }
            save()

        # D. what megafilter keeps at 30 days: one hour of pump.fun
        w = probe.megafilter_window(cg, "pump-fun", 720.0, 721.0, max_pages=40, label="kept_30d")
        kept = w["_pools"]
        tok = lookup_tokens(cg, sorted({v["base"] for v in kept.values()}), "kept_30d")
        ages = []
        for v in kept.values():
            t = tok.get(v["base"]) or {}
            if t.get("last_trade_timestamp"):
                ages.append((time.time() - float(t["last_trade_timestamp"])) / 86400)
        ages.sort()
        out["kept_30d_pump_fun_one_hour"] = {
            "pools": len(kept), "stop": w["stop_reason"],
            "zero_trades_24h": w["zero_trades_24h"],
            "completed": sum(1 for v in kept.values() if ((tok.get(v["base"]) or {}).get("launchpad_details") or {}).get("completed")),
            "by_quote": w["by_quote"],
            "days_since_last_trade": {"n": len(ages), "min": ages[0] if ages else None, "median": ages[len(ages) // 2] if ages else None, "max": ages[-1] if ages else None},
            "reserve_in_usd": sorted(float(v["reserve_in_usd"] or 0) for v in kept.values()),
        }
        save()

        # C. other launchpads and the pools tokens graduate to: one-hour windows at four ages
        out["other_dexes_one_hour"] = {}
        for dex in OTHER_LAUNCHPADS + DESTINATIONS:
            row = {}
            for name, h in (("2h", 2.0), ("7d", 168.0), ("14d", 336.0), ("30d", 720.0)):
                w = probe.megafilter_window(cg, dex, h, h + 1.0, max_pages=40, label=f"other_{dex}_{name}")
                row[name] = {"pools": w["distinct_pools"], "zero_trades_24h": w["zero_trades_24h"], "stop": w["stop_reason"]}
            out["other_dexes_one_hour"][dex] = row
            save()
        out["finished_at"] = probe._iso(time.time())
        save()
    finally:
        store.close()
        cg.close()
    print("written", OUT, "credits used so far:", out.get("credits_used_so_far"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
