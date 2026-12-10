"""Step 2: probe what the data source can and cannot do, before any outcome is pulled.

Each section answers one question and writes what it saw to `probe.json`.
Nothing here is interpreted automatically: the sections record counts, ranges
and error bodies, and the decisions that follow from them (full count or
sample, launch window, call budget) are written into METHODS.md as a dated
amendment.

Questions:

1. account      What plan, rate limit and credit balance does the key have?
2. dexes        Which Solana DEX ids exist (which of them are launchpads)?
3. megafilter   Does it return every pool created in a window, dead ones
                included, and how deep does paging go? Counted against
                on-chain creations for the same window.
4. lookup       How many tokens fit in one multi-lookup, and which fields
                come back for a dead token?
5. composition  What do the pool's reserve fields measure on a bonding curve:
                real money or the curve's own pricing? Compared with the
                on-chain account at the same moment.
6. history      How far back do liquidity events and trades go, and are a
                dead pool's trades still served?
7. stream       Which event types and which launchpads does the new-token
                stream carry? (Read from the recorder's stored frames.)
8. quotes       Do the quote-asset addresses in config resolve to the symbols
                we think they are?
"""

from __future__ import annotations

import base64
import json
import random
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .cg import CoinGecko
from .chain import Rpc, count_signatures, get_transaction, pump_creations_in_tx, pump_mint_authority
from .store import read_rows

NET = "solana"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _parse_ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _err(r) -> dict:
    return {"status": r.status, "body": r.body[:400].decode("utf-8", "replace")}


# 1 ---------------------------------------------------------------------------

def probe_account(cg: CoinGecko) -> dict:
    r = cg.get("/key", kind="key")
    return r.json() if r.ok else _err(r)


# 2 ---------------------------------------------------------------------------

def probe_dexes(cg: CoinGecko) -> dict:
    dexes = []
    for page in range(1, 30):
        r = cg.get(f"/onchain/networks/{NET}/dexes", {"page": page}, kind="dexes")
        if not r.ok:
            return {"error": _err(r), "dexes": dexes}
        data = r.json().get("data", [])
        if not data:
            break
        dexes += [{"id": d["id"], "name": d["attributes"]["name"]} for d in data]
    return {"count": len(dexes), "dexes": dexes}


# 3 ---------------------------------------------------------------------------

def megafilter_window(cg: CoinGecko, dex: str | None, hour_min: float, hour_max: float, max_pages: int = 80, label: str = "") -> dict:
    """Page through every pool created between `hour_min` and `hour_max` hours ago."""
    asked_at = time.time()
    pools: dict[str, dict] = {}
    pages = []
    stop_reason = "max_pages"
    for page in range(1, max_pages + 1):
        params = {
            "networks": NET,
            "sort": "pool_created_at_desc",
            "pool_created_hour_min": hour_min,
            "pool_created_hour_max": hour_max,
            "include": "base_token,quote_token,dex",
            "page": page,
        }
        if dex:
            params["dexes"] = dex
        r = cg.get("/onchain/pools/megafilter", params, kind="megafilter", meta={"probe": label, "page": page})
        if not r.ok:
            stop_reason = f"http_{r.status}"
            pages.append({"page": page, **_err(r)})
            break
        data = r.json().get("data", [])
        if not data:
            stop_reason = "empty_page"
            break
        new = 0
        for p in data:
            a = p["attributes"]
            if a["address"] not in pools:
                new += 1
            pools[a["address"]] = {
                "created": _parse_ts(a["pool_created_at"]),
                "dex": p["relationships"]["dex"]["data"]["id"],
                "base": p["relationships"]["base_token"]["data"]["id"].split("_", 1)[-1],
                "quote": p["relationships"]["quote_token"]["data"]["id"].split("_", 1)[-1],
                "reserve_in_usd": a.get("reserve_in_usd"),
                "h24_tx": (a.get("transactions") or {}).get("h24"),
            }
        created = [_parse_ts(p["attributes"]["pool_created_at"]) for p in data]
        pages.append({"page": page, "n": len(data), "new": new, "newest": _iso(max(created)), "oldest": _iso(min(created))})
        if new == 0:
            stop_reason = "page_repeats"
            break
    created_all = sorted(v["created"] for v in pools.values())
    return {
        "label": label,
        "dex": dex,
        "asked_at": _iso(asked_at),
        "nominal_window": [_iso(asked_at - hour_max * 3600), _iso(asked_at - hour_min * 3600)],
        "pages_fetched": len(pages),
        "stop_reason": stop_reason,
        "distinct_pools": len(pools),
        "returned_range": [_iso(created_all[0]), _iso(created_all[-1])] if created_all else None,
        "by_dex": dict(Counter(v["dex"] for v in pools.values())),
        "by_quote": dict(Counter(v["quote"] for v in pools.values()).most_common(15)),
        "zero_trades_24h": sum(1 for v in pools.values() if v["h24_tx"] and (v["h24_tx"].get("buys", 0) + v["h24_tx"].get("sells", 0)) == 0),
        "pages": pages,
        "_pools": pools,
    }


def compare_with_chain(rpc: Rpc, window: dict, sample: int = 40, seed: int = 20261210) -> dict:
    """On-chain pump.fun creations for the window against what megafilter returned.

    Two comparisons: the count over the inner part of the window, and a random
    sample of creations looked up by bonding-curve address among the pools
    returned (pump.fun pool address = bonding-curve account).
    """
    start = _parse_ts(window["nominal_window"][0]) + 20
    end = _parse_ts(window["nominal_window"][1]) - 20
    w = count_signatures(rpc, pump_mint_authority(), int(start), int(end))
    pools = window["_pools"]
    listed = sum(1 for v in pools.values() if v["dex"] == "pump-fun" and start <= v["created"] < end)
    rng = random.Random(seed)
    picks = rng.sample(w.signatures, min(sample, len(w.signatures)))
    matched, missing, multi = 0, [], 0
    for sig in picks:
        tx = get_transaction(rpc, sig)
        found = pump_creations_in_tx(tx) if tx else []
        multi += int(len(found) > 1)
        for f in found[:1]:
            if f["bonding_curve"] in pools:
                matched += 1
            else:
                missing.append({"signature": sig, "mint": f["mint"], "bonding_curve": f["bonding_curve"]})
    return {
        "window": [_iso(start), _iso(end)],
        "onchain_creations": w.succeeded,
        "onchain_failed_tx": w.failed,
        "megafilter_pump_fun_pools_in_window": listed,
        "count_ratio": listed / w.succeeded if w.succeeded else None,
        "sampled": len(picks),
        "sample_found_in_megafilter": matched,
        "sample_missing": missing,
        "sample_tx_with_several_creations": multi,
    }


def probe_megafilter(cg: CoinGecko, rpc: Rpc) -> dict:
    out = {}
    # A fresh window, one a week old, one thirty days old: six minutes each (about 200 pump.fun pools).
    for label, hmin in (("fresh_1h", 1.0), ("age_7d", 168.0), ("age_30d", 720.0)):
        w = megafilter_window(cg, "pump-fun", hmin, hmin + 0.1, label=label)
        try:
            w["chain"] = compare_with_chain(rpc, w)
        except Exception as e:
            w["chain"] = {"error": f"{type(e).__name__}: {e}"[:300]}
        w.pop("_pools")
        out[label] = w
    # Paging depth: a full hour of all launch activity, no DEX filter.
    deep = megafilter_window(cg, None, 2.0, 3.0, max_pages=150, label="depth_1h_all_dexes")
    deep.pop("_pools")
    deep["pages"] = deep["pages"][:3] + deep["pages"][-3:]
    out["depth"] = deep
    # Whole-hour bounds only? Ask for a half-hour window and see what comes back.
    frac = megafilter_window(cg, "pump-fun", 5.0, 5.5, max_pages=3, label="fractional_hours")
    frac.pop("_pools")
    out["fractional_hours"] = {k: frac[k] for k in ("nominal_window", "returned_range", "stop_reason", "pages")}
    return out


# 4 ---------------------------------------------------------------------------

def probe_lookup(cg: CoinGecko, token_addresses: list[str]) -> dict:
    out = {}
    for n in (30, 50, 100):
        batch = token_addresses[:n]
        if len(batch) < n:
            break
        r = cg.get(
            f"/onchain/networks/{NET}/tokens/multi/{','.join(batch)}",
            {"include": "top_pools", "include_composition": "true", "include_inactive_source": "true"},
            kind="tokens_multi",
            meta={"probe": f"multi_{n}"},
        )
        if not r.ok:
            out[f"{n}_addresses"] = _err(r)
            continue
        d = r.json()
        data = d.get("data", [])
        out[f"{n}_addresses"] = {
            "returned": len(data),
            "attribute_keys": sorted(data[0]["attributes"].keys()) if data else [],
            "included_keys": sorted((d.get("included") or [{}])[0].get("attributes", {}).keys()),
            "with_last_trade_timestamp": sum(1 for x in data if x["attributes"].get("last_trade_timestamp")),
            "with_launchpad_details": sum(1 for x in data if x["attributes"].get("launchpad_details")),
            "example": data[0]["attributes"] if data else None,
        }
    return out


# 5 ---------------------------------------------------------------------------

# BondingCurve account layout, in order, from pump.fun's idl/pump.json (after the
# 8-byte discriminator). Older accounts are shorter; missing fields read as None.
BONDING_CURVE_LAYOUT = (
    ("virtual_token_reserves", "u64"),
    ("virtual_quote_reserves", "u64"),
    ("real_token_reserves", "u64"),
    ("real_quote_reserves", "u64"),
    ("token_total_supply", "u64"),
    ("complete", "bool"),
    ("creator", "pubkey"),
    ("is_mayhem_mode", "bool"),
    ("is_cashback_coin", "bool"),
    ("quote_mint", "pubkey"),
    ("creator_fee_bps", "u64"),
    ("can_edit_creator_fee", "bool"),
    ("is_holder_reward", "bool"),
    ("creator_fee", "u64"),
    ("protocol_fees", "u64"),
    ("depth", "u8"),
    ("initial_virtual_quote_reserves", "u64"),
    ("post_complete_base_out", "u64"),
    ("post_complete_quote_in", "u64"),
    ("created_at_slot", "u64"),
    ("tax_exempt_creator", "pubkey"),
)
_SIZES = {"u64": 8, "u8": 1, "bool": 1, "pubkey": 32}
BONDING_CURVE_DISCRIMINATOR = bytes.fromhex("17b7f83760d8ac60")
NATIVE_QUOTE = "11111111111111111111111111111111"  # quote_mint value for a SOL-paired coin


def decode_bonding_curve(raw: bytes) -> dict:
    """pump.fun BondingCurve account. `real_quote_reserves` is the money actually on the curve.

    The account's lamport balance is not: it also holds rent and fees waiting to
    be swept (`creator_fee`, `protocol_fees`). `virtual_quote_reserves` is a
    pricing parameter and differs by coin type (mayhem-mode coins start higher).
    """
    if raw[:8] != BONDING_CURVE_DISCRIMINATOR:
        raise ValueError("not a pump.fun BondingCurve account")
    from solders.pubkey import Pubkey

    out, off = {}, 8
    for name, ty in BONDING_CURVE_LAYOUT:
        n = _SIZES[ty]
        if off + n > len(raw):
            out[name] = None
            continue
        chunk = raw[off:off + n]
        off += n
        if ty == "bool":
            out[name] = bool(chunk[0])
        elif ty == "pubkey":
            out[name] = str(Pubkey.from_bytes(chunk))
        else:
            out[name] = int.from_bytes(chunk, "little")
    return out


def probe_composition(cg: CoinGecko, rpc: Rpc, pools: list[dict]) -> dict:
    """CoinGecko's reserve fields for curve pools next to the on-chain account, fetched together."""
    rows = []
    for p in pools:
        r = cg.get(
            f"/onchain/networks/{NET}/pools/{p['address']}",
            {"include": "base_token,quote_token,dex", "include_composition": "true"},
            kind="pool",
            meta={"probe": "composition"},
        )
        acct = rpc.call("getAccountInfo", [p["address"], {"encoding": "base64", "commitment": "confirmed"}])
        if not r.ok or not acct or not acct.get("value"):
            rows.append({"pool": p["address"], "error": _err(r) if not r.ok else "no account"})
            continue
        d = r.json()
        a = d["data"]["attributes"]
        dec = {i["id"]: i["attributes"].get("decimals") for i in d.get("included", []) if i["type"] == "token"}
        q_dec = dec.get(d["data"]["relationships"]["quote_token"]["data"]["id"], 9)
        chain = decode_bonding_curve(base64.b64decode(acct["value"]["data"][0]))
        rows.append(
            {
                "pool": p["address"],
                "cg_reserve_in_usd": a.get("reserve_in_usd"),
                "cg_quote_token_balance": a.get("quote_token_balance"),
                "cg_quote_token_liquidity_usd": a.get("quote_token_liquidity_usd"),
                "cg_base_token_liquidity_usd": a.get("base_token_liquidity_usd"),
                "cg_quote_price_usd": a.get("quote_token_price_usd"),
                "chain_real_quote": chain["real_quote_reserves"] / 10**q_dec,
                "chain_virtual_quote": chain["virtual_quote_reserves"] / 10**q_dec,
                "chain_fees_waiting": ((chain["creator_fee"] or 0) + (chain["protocol_fees"] or 0)) / 10**q_dec,
                "chain_complete": chain["complete"],
                "chain_mayhem_mode": chain["is_mayhem_mode"],
                "chain_quote_mint": chain["quote_mint"],
                "chain_depth": chain["depth"],
            }
        )
    return {"rows": rows}


# 6 ---------------------------------------------------------------------------

def probe_history(cg: CoinGecko, old_pool: str | None, dead_pool: dict | None) -> dict:
    out = {}
    if old_pool:
        oldest, pages, cursor = None, 0, None
        while pages < 60:
            params = {"per_page": 50}
            if cursor:
                params["cursor"] = cursor
            r = cg.get(f"/onchain/networks/{NET}/pools/{old_pool}/liquidity_events", params, kind="liquidity_events", meta={"probe": "history"})
            if not r.ok:
                out["liquidity_events_error"] = _err(r)
                break
            d = r.json()
            pages += 1
            for e in d.get("data", []):
                ts = e["attributes"]["block_timestamp"]
                oldest = ts if oldest is None or ts < oldest else oldest
            cursor = (d.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        out["liquidity_events"] = {"pool": old_pool, "pages": pages, "oldest_event": oldest, "reached_end": not cursor}
        trades = {}
        for days_back in (1, 30, 90, 180, 365):
            to = time.time() - (days_back - 1) * 86400
            r = cg.get(
                f"/onchain/networks/{NET}/pools/{old_pool}/trades/range",
                {"from": int(to - 86400), "to": int(to), "per_page": 300, "include_anomalous": "true"},
                kind="pool_trades_range",
                meta={"probe": "history", "days_back": days_back},
            )
            if r.ok:
                data = r.json().get("data", [])
                trades[f"{days_back}d_back"] = {
                    "n": len(data),
                    "anomalous": sum(1 for t in data if t["attributes"].get("is_anomalous")),
                    "has_next": bool((r.json().get("meta") or {}).get("next_cursor")),
                }
            else:
                trades[f"{days_back}d_back"] = _err(r)
        out["trades_range_old_pool"] = trades
    if dead_pool:
        t0 = dead_pool["created"]
        r = cg.get(
            f"/onchain/networks/{NET}/tokens/{dead_pool['base']}/trades/range",
            {"from": int(t0 - 60), "to": int(t0 + 86400), "per_page": 300, "include_anomalous": "true"},
            kind="token_trades_range",
            meta={"probe": "dead_pool"},
        )
        out["dead_token_trades"] = (
            {"token": dead_pool["base"], "n": len(r.json().get("data", [])), "first_row": (r.json().get("data") or [None])[-1]}
            if r.ok
            else _err(r)
        )
        r = cg.get(
            f"/onchain/networks/{NET}/pools/{dead_pool['address']}/ohlcv/minute",
            {"before_timestamp": int(t0 + 3600), "limit": 100, "include_empty_intervals": "true", "currency": "token"},
            kind="pool_ohlcv",
            meta={"probe": "dead_pool"},
        )
        out["dead_pool_ohlcv"] = (
            {"candles": len(r.json()["data"]["attributes"]["ohlcv_list"])} if r.ok else _err(r)
        )
    return out


# 7 ---------------------------------------------------------------------------

def probe_stream(cg: CoinGecko, raw_root: str | Path, sample: int = 90, seed: int = 20261210) -> dict:
    t = read_rows(raw_root, source="coingecko-ws", kind="onchain_new_token", columns=["fetched_at", "body"])
    events = []
    for body in t.column("body").to_pylist():
        try:
            d = json.loads(body)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("ty"):
            events.append(d)
    if not events:
        return {"frames": t.num_rows, "events": 0, "note": "no events recorded yet"}
    by_type = Counter(e["ty"] for e in events)
    span = max(e["t"] for e in events) - min(e["t"] for e in events)
    rng = random.Random(seed)
    dex_by_type: dict[str, Counter] = {}
    for ty in by_type:
        pool_addrs = [e["pa"] for e in events if e["ty"] == ty and e.get("pa")]
        picks = rng.sample(pool_addrs, min(sample, len(pool_addrs)))
        counts: Counter = Counter()
        for i in range(0, len(picks), 30):
            r = cg.get(
                f"/onchain/networks/{NET}/pools/multi/{','.join(picks[i:i + 30])}",
                {"include": "dex"},
                kind="pools_multi",
                meta={"probe": "stream", "event_type": ty},
            )
            if r.ok:
                for p in r.json().get("data", []):
                    counts[p["relationships"]["dex"]["data"]["id"]] += 1
        dex_by_type[ty] = counts
    return {
        "frames": t.num_rows,
        "events": len(events),
        "span_seconds": span,
        "by_type": dict(by_type),
        "per_minute": {k: round(v / span * 60, 2) for k, v in by_type.items()} if span else None,
        "dex_of_sampled_pools_by_type": {k: dict(v) for k, v in dex_by_type.items()},
    }


# 8 ---------------------------------------------------------------------------

def probe_quotes(cg: CoinGecko, config_path: str | Path = "config/quote_assets.json") -> dict:
    cfg = json.loads(Path(config_path).read_text())[NET]
    r = cg.get(f"/onchain/networks/{NET}/tokens/multi/{','.join(cfg)}", kind="tokens_multi", meta={"probe": "quotes"})
    if not r.ok:
        return _err(r)
    got = {x["attributes"]["address"]: x["attributes"] for x in r.json().get("data", [])}
    return {
        addr: {
            "expected": sym,
            "api_symbol": (got.get(addr) or {}).get("symbol"),
            "api_name": (got.get(addr) or {}).get("name"),
            "coingecko_coin_id": (got.get(addr) or {}).get("coingecko_coin_id"),
            "match": (got.get(addr) or {}).get("symbol", "").upper().replace("WSOL", "SOL") == sym.upper(),
        }
        for addr, sym in cfg.items()
    }


# -----------------------------------------------------------------------------

def run_all(cg: CoinGecko, rpc: Rpc, raw_root: str | Path, out_path: str | Path) -> dict:
    out_path = Path(out_path)
    report: dict = {"started_at": _iso(time.time()), "tier": cg.tier}

    def section(name, fn):
        try:
            report[name] = fn()
        except Exception as e:  # one failed question must not lose the others
            report[name] = {"error": f"{type(e).__name__}: {e}"[:500]}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=1, sort_keys=True, default=str) + "\n")

    section("account", lambda: probe_account(cg))
    section("dexes", lambda: probe_dexes(cg))
    section("quotes", lambda: probe_quotes(cg))

    fresh = megafilter_window(cg, "pump-fun", 0.2, 0.3, max_pages=20, label="fresh_for_lookups")
    pools = [{"address": a, **v} for a, v in fresh["_pools"].items()]
    section("lookup", lambda: probe_lookup(cg, [p["base"] for p in pools]))
    section("composition", lambda: probe_composition(cg, rpc, pools[:15]))
    section("megafilter", lambda: probe_megafilter(cg, rpc))

    def history():
        old = megafilter_window(cg, "pumpswap", 24.0 * 150, 24.0 * 400, max_pages=1, label="old_pumpswap")
        old_pool = next(iter(old["_pools"]), None)
        aged = megafilter_window(cg, "pump-fun", 720.0, 720.1, max_pages=3, label="dead_candidates")
        dead = next(
            ({"address": a, **v} for a, v in aged["_pools"].items()
             if v["h24_tx"] and v["h24_tx"].get("buys", 0) + v["h24_tx"].get("sells", 0) == 0),
            None,
        )
        return {"old_pool": old_pool, "dead_pool": dead, **probe_history(cg, old_pool, dead)}

    section("history", history)
    section("stream", lambda: probe_stream(cg, raw_root))
    report["finished_at"] = _iso(time.time())
    if cg.budget is not None:
        report["credits_used_so_far"] = cg.budget.credits
    out_path.write_text(json.dumps(report, indent=1, sort_keys=True, default=str) + "\n")
    return report
