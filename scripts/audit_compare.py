"""Check (b), second reading: set two readings of the Solana ledger beside each other and beside the tables.

Two readers, working apart and by different methods, wrote down for every
sampled token what the ledger shows (scripts/audit_sample.py, checks/6b_audit_spec.md):
when each pool was created, what it held at given moments, when it last
swapped before them, and the most it ever held. Neither was told what the
tables say. This script

  1. compares the two readings with each other, measurement by measurement;
  2. applies the definitions of METHODS.md to each reading (real liquidity of at
     least the floor, a swap within the silence window) and compares the verdict
     with what the tables say: launch time, alive or not at the snapshot and at
     seven days, the end, and "never reached the floor";
  3. lists every disagreement for a written ruling.

SOL is priced from an exchange's hourly candles (Binance, with Kraken beside it),
not from CoinGecko; dollar stablecoins count as one dollar. A pool whose quote side
is any other asset cannot be priced here without the API the tables came from, and
is reported as not priced.

    uv run python scripts/audit_compare.py --sample checks/6b_audit_sample.json --claims checks/6b_audit_claims.json \
        --reading A=path/to/readerA/reading.json --reading B=path/to/readerB/reading.json --out checks/6b_audit.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

SOL = "So11111111111111111111111111111111111111112"
STABLE = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
    "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB": "USD1", "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD",
    "USDSwr9ApdHk5bvJKMjzff41FfuX8bSxdKcR81vTwcA": "USDS",
}
FLOOR, WINDOW = 5_000.0, 86_400.0
LAUNCH_TOLERANCE_S = 10.0          # as in the first reading
NEAR = 0.05                        # within 5% of the floor a verdict can turn on the price used
EXPLORER = "https://solscan.io/tx/"


def sol_prices(t_min: float, t_max: float, cache: Path) -> dict:
    """Hourly SOL/USD closes from two exchanges: {source: {hour_start: close}}."""
    if cache.exists():
        got = json.loads(cache.read_text())
        if got["from"] <= t_min and got["to"] >= t_max:
            return got
    lo, hi = int(t_min // 3600 * 3600) - 3600, int(t_max // 3600 * 3600) + 3600
    out = {"from": t_min, "to": t_max, "binance_SOLUSDT_1h_close": {}, "kraken_SOLUSD_1h_close": {}}
    with httpx.Client(timeout=30) as c:
        t = lo
        while t <= hi:
            rows = c.get("https://api.binance.com/api/v3/klines", params={"symbol": "SOLUSDT", "interval": "1h", "startTime": t * 1000, "limit": 1000}).json()
            if not rows:
                break
            for r in rows:
                out["binance_SOLUSDT_1h_close"][str(r[0] // 1000)] = float(r[4])
            t = rows[-1][0] // 1000 + 3600
        try:
            rows = c.get("https://api.kraken.com/0/public/OHLC", params={"pair": "SOLUSD", "interval": 60, "since": lo}).json()["result"]
            for r in next(v for k, v in rows.items() if k != "last"):
                out["kraken_SOLUSD_1h_close"][str(int(r[0]))] = float(r[4])
        except Exception:      # the second source is a cross-check, not a dependency
            pass
    cache.write_text(json.dumps(out, indent=1) + "\n")
    return out


class Prices:
    def __init__(self, table: dict):
        self.main = {int(k): v for k, v in table["binance_SOLUSDT_1h_close"].items()}
        self.other = {int(k): v for k, v in table["kraken_SOLUSD_1h_close"].items()}

    def sol(self, t: float) -> float | None:
        h = int(t // 3600 * 3600)
        return self.main.get(h) or self.main.get(h - 3600) or self.other.get(h)

    def spread(self) -> float | None:
        both = [abs(self.main[h] / self.other[h] - 1.0) for h in self.main if h in self.other]
        return max(both) if both else None


def usd(balances: list | None, t: float, px: Prices) -> tuple[float | None, list[str]]:
    """Dollar value of a pool's quote side, and the assets that could not be priced."""
    if balances is None:
        return None, []
    total, unpriced = 0.0, []
    for b in balances:
        amount = b.get("amount")
        if not amount:
            continue
        if b["mint"] == SOL:
            p = px.sol(t)
            if p is None:
                return None, ["SOL price missing"]
            total += amount * p
        elif b["mint"] in STABLE:
            total += amount
        else:
            unpriced.append(b["mint"])
    return total, unpriced


def clopper_pearson(k: int, n: int) -> list[float | None]:
    """Exact 95% interval for k of n."""
    if n == 0:
        return [None, None]
    from scipy.stats import beta

    lo = 0.0 if k == 0 else float(beta.ppf(0.025, k, n - k + 1))
    hi = 1.0 if k == n else float(beta.ppf(0.975, k + 1, n - k))
    return [lo, hi]


def read_token(tok: dict, claim: dict, px: Prices) -> dict:
    """What one reading says about one token, in the terms of METHODS.md."""
    pools = {p["address"]: p for p in tok.get("pools", [])}
    launch = pools.get(claim["launch_pool"]) or {}
    creation = launch.get("creation") or {}
    out = {"creation": creation.get("time") if creation.get("reached_start", True) else None, "creation_signature": creation.get("signature"), "moments": {}, "problems": []}
    for p in pools.values():
        out["problems"] += [f"{p['address'][:8]}: {x}" for x in (p.get("problems") or [])]
    moments = sorted({r["moment"] for p in pools.values() for r in (p.get("reads") or [])})
    for m in moments:
        total, unpriced, last_swap, next_swap, unread, cites = 0.0, [], None, None, 0, []
        for p in pools.values():
            r = next((x for x in (p.get("reads") or []) if abs(x["moment"] - m) < 1e-3), None)
            if r is None or (r.get("balances") is None and r.get("last_tx") is not None):
                unread += 1
                continue
            v, un = usd(r.get("balances") or [], m, px)
            if v is None:
                unread += 1
                continue
            total += v
            unpriced += un
            if r.get("last_tx") and v > 0:
                cites.append(r["last_tx"]["signature"])
            if r.get("last_swap") and (last_swap is None or r["last_swap"]["time"] > last_swap["time"]):
                last_swap = r["last_swap"]
            if r.get("next_swap") and (next_swap is None or r["next_swap"]["time"] < next_swap["time"]):
                next_swap = r["next_swap"]
            if r.get("last_swap_search") == "not_found_in_200" or (r.get("next_swap_search") == "not_found_in_200"):
                out["problems"].append(f"{p['address'][:8]}: swap search cut at 200 transactions at {m:.0f}")
        out["moments"][m] = {"usd": total, "unpriced": sorted(set(unpriced)), "pools_unread": unread, "last_swap": last_swap, "next_swap": next_swap, "cites": cites[:3]}
    peaks = [p["peak"] for p in pools.values() if p.get("peak") and p["peak"].get("amount") is not None]
    peak_usd, peak_at, complete = None, None, True
    for pk in peaks:
        v, un = usd([{"mint": pk["mint"], "amount": pk["amount"]}], pk["time"], px)
        complete &= bool(pk.get("complete"))
        if v is not None and not un and (peak_usd is None or v > peak_usd):
            peak_usd, peak_at = v, pk
    out["peak_usd"], out["peak"], out["peak_complete"] = peak_usd, peak_at, complete and bool(peaks)
    return out


def near(x: float | None) -> bool:
    return x is not None and abs(x / FLOOR - 1.0) <= NEAR


def verdicts(r: dict, claim: dict, snapshot: float) -> dict:
    """Each claim of the tables against one reading: agree, disagree or not_checked, with what was seen."""
    v = {}
    # launch time
    if r["creation"] is None:
        v["launch"] = {"verdict": "not_checked", "why": "the start of the launch pool's history was not reached"}
    else:
        diff = r["creation"] - claim["launch"]
        v["launch"] = {"verdict": "agree" if abs(diff) <= LAUNCH_TOLERANCE_S else "disagree", "ledger": r["creation"], "difference_s": diff, "signature": r["creation_signature"]}

    def state(moment: float) -> dict:
        m = r["moments"].get(moment)
        if m is None:
            m = next((x for k, x in r["moments"].items() if abs(k - moment) < 1.0), None)
        if m is None:
            return {"alive": None, "why": "no reading at this moment"}
        if m["pools_unread"]:
            return {"alive": None, "why": f"{m['pools_unread']} pool(s) could not be read", "usd": m["usd"]}
        traded = m["last_swap"] is not None and m["last_swap"]["time"] > moment - WINDOW
        if m["unpriced"] and m["usd"] < FLOOR:
            return {"alive": None, "why": "part of the quote side is an asset that cannot be priced without the API", "usd": m["usd"], "unpriced": m["unpriced"]}
        return {"alive": bool(m["usd"] >= FLOOR and traded), "usd": m["usd"], "traded_in_window": traded,
                "last_swap": m["last_swap"], "next_swap": m["next_swap"], "near_floor": near(m["usd"]), "cites": m["cites"]}

    def judge(name: str, moment: float, says_alive: bool) -> None:
        s = state(moment)
        if s["alive"] is None:
            v[name] = {"verdict": "not_checked", **s}
        else:
            v[name] = {"verdict": "agree" if s["alive"] == says_alive else "disagree", "tables_say_alive": says_alive, **s}

    judge("alive_at_snapshot", snapshot, not claim["ended"])
    if claim.get("seven_days") is not None and claim.get("alive_at_7d") is not None:
        judge("alive_at_7_days", claim["seven_days"], claim["alive_at_7d"])
    # the end
    if claim["ended"] and claim["cause"] == "never_reached_floor":
        if r["peak_usd"] is None:
            v["end"] = {"verdict": "not_checked", "why": "no peak could be read or priced"}
        else:
            ok = r["peak_usd"] < FLOOR
            v["end"] = {"verdict": "agree" if ok else "disagree", "claim": "never held the floor", "largest_seen_usd": r["peak_usd"], "every_transaction_read": r["peak_complete"],
                        "near_floor": near(r["peak_usd"]), "signature": (r["peak"] or {}).get("signature")}
    elif claim["ended"] and claim["end"] is not None:
        s = state(claim["end"])
        if s.get("alive") is None and "usd" not in s:
            v["end"] = {"verdict": "not_checked", **s}
        elif claim["cause"] == "trading_stopped":
            nxt = s.get("next_swap")
            quiet = nxt is None or nxt["time"] - claim["end"] >= WINDOW
            held = s["usd"] >= FLOOR
            v["end"] = {"verdict": "agree" if quiet and held else "disagree", "claim": "last trade at the end, the floor still held, then a silent window",
                        "usd_at_end": s["usd"], "next_swap_after_s": None if nxt is None else nxt["time"] - claim["end"], "near_floor": near(s["usd"]), "cites": s.get("cites")}
        else:
            # fell below the floor at the end: at or below it right after, and above it at some time before
            was_above = r["peak_usd"] is not None and r["peak_usd"] >= FLOOR
            below = s["usd"] < FLOOR
            if r["peak_usd"] is None:
                v["end"] = {"verdict": "not_checked", "why": "no peak could be read or priced", "usd_right_after_end": s["usd"]}
            else:
                v["end"] = {"verdict": "agree" if was_above and below else "disagree", "claim": "held the floor, then fell below it at the end", "usd_right_after_end": s["usd"],
                            "largest_seen_usd": r["peak_usd"], "every_transaction_read": r["peak_complete"], "near_floor": near(s["usd"]), "cites": s.get("cites")}
    return v


def between_readers(a: dict, b: dict) -> dict:
    """Do two readings of one token say the same? Raw measurements, before any definition is applied."""
    out = {"compared": 0, "differ": []}

    def same(name: str, x, y, tol_abs: float, tol_rel: float = 0.0) -> None:
        if x is None or y is None:
            return
        out["compared"] += 1
        if abs(x - y) > max(tol_abs, tol_rel * max(abs(x), abs(y))):
            out["differ"].append({"what": name, "A": x, "B": y})

    same("creation time", a["creation"], b["creation"], 2.0)
    for m in sorted(set(a["moments"]) & set(b["moments"])):
        x, y = a["moments"][m], b["moments"][m]
        if not x["pools_unread"] and not y["pools_unread"]:
            same(f"dollars held at {m:.0f}", x["usd"], y["usd"], 5.0, 0.01)
        if x["last_swap"] and y["last_swap"]:
            same(f"last swap before {m:.0f}", x["last_swap"]["time"], y["last_swap"]["time"], 2.0)
        if x["next_swap"] and y["next_swap"]:
            same(f"next swap after {m:.0f}", x["next_swap"]["time"], y["next_swap"]["time"], 2.0)
    if a["peak_complete"] and b["peak_complete"]:
        same("largest balance, in dollars", a["peak_usd"], b["peak_usd"], 5.0, 0.01)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", required=True)
    ap.add_argument("--claims", required=True)
    ap.add_argument("--reading", action="append", required=True, help="NAME=path, twice")
    ap.add_argument("--prices", default=None, help="where the exchange candles are kept (default: beside --out)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--record", action="store_true", help="write check (b)'s entry in checks/register.json")
    ap.add_argument("--first-reading", default="checks/6b_handcheck.json")
    a = ap.parse_args()
    sample, claims = json.loads(Path(a.sample).read_text()), json.loads(Path(a.claims).read_text())
    snapshot = float(sample["snapshot"])
    by_claim = {(c["cohort"], c["token"]): c for c in claims["tokens"]}
    pools_of = {(s["cohort"], s["token"]): s for s in sample["tokens"]}
    moments = [m for s in sample["tokens"] for m in s["read_at"]]
    px = Prices(sol_prices(min(moments) - 40 * 86400, max(moments) + 86400, Path(a.prices or Path(a.out).with_name("6b_audit_sol_prices.json"))))

    readings = {}
    for spec in a.reading:
        name, path = spec.split("=", 1)
        doc = json.loads(Path(path).read_text())
        readings[name] = {"meta": {k: doc.get(k) for k in ("endpoint_host", "method")}, "tokens": {t["token"]: t for t in doc["tokens"]}}
    names = sorted(readings)

    rows = []
    for key, claim in sorted(by_claim.items(), key=lambda kv: (kv[1]["stratum"], kv[0][1])):
        claim = {**claim, "launch_pool": pools_of[key]["launch_pool"]}
        row = {"token": claim["token"], "cohort": claim["cohort"], "stratum": claim["stratum"], "launchpad": claim["launchpad"],
               "tables": {k: claim[k] for k in ("launch", "ended", "end", "cause", "alive_at_7d", "migrated", "final_liquidity_usd")}, "readers": {}}
        read = {}
        for n in names:
            tok = readings[n]["tokens"].get(claim["token"])
            if tok is None:
                row["readers"][n] = {"read": False}
                continue
            read[n] = read_token(tok, claim, px)
            row["readers"][n] = {"read": True, "verdicts": verdicts(read[n], claim, snapshot), "problems": read[n]["problems"][:6]}
        if len(read) == 2:
            row["between_readers"] = between_readers(read[names[0]], read[names[1]])
        rows.append(row)

    checks_ = ("launch", "alive_at_snapshot", "alive_at_7_days", "end")

    # The two readings combined (METHODS.md, Amendment 12, point 9): the verdict both give, or the one
    # reader's when the other could not check; different verdicts are "readers differ", not checked.
    for r in rows:
        r["combined"] = {}
        for c in checks_:
            vs = [r["readers"][n]["verdicts"][c]["verdict"] for n in names if r["readers"].get(n, {}).get("read") and c in r["readers"][n]["verdicts"]]
            decided = {v for v in vs if v != "not_checked"}
            if not vs:
                continue
            r["combined"][c] = "readers_differ" if len(decided) > 1 else (decided.pop() if decided else "not_checked")

    def tally(subset: list, reader: str) -> dict:
        out = {}
        for c in checks_:
            vs = [r["readers"][reader]["verdicts"][c]["verdict"] for r in subset if r["readers"].get(reader, {}).get("read") and c in r["readers"][reader]["verdicts"]]
            agree, disagree = vs.count("agree"), vs.count("disagree")
            out[c] = {"agree": agree, "disagree": disagree, "not_checked": vs.count("not_checked"), "agreement": agree / (agree + disagree) if agree + disagree else None,
                      "agreement_ci95": clopper_pearson(agree, agree + disagree)}
        return out

    def tally_combined(subset: list) -> dict:
        out = {}
        for c in checks_:
            vs = [r["combined"][c] for r in subset if c in r.get("combined", {})]
            agree, disagree = vs.count("agree"), vs.count("disagree")
            out[c] = {"agree": agree, "disagree": disagree, "readers_differ": vs.count("readers_differ"), "not_checked": vs.count("not_checked"),
                      "agreement": agree / (agree + disagree) if agree + disagree else None, "agreement_ci95": clopper_pearson(agree, agree + disagree)}
        return out

    strata = {}
    for name, s in claims["strata"].items():
        subset = [r for r in rows if r["stratum"] == name]
        strata[name] = {**s, "combined": tally_combined(subset), **{f"reader_{n}": tally(subset, n) for n in names}}
    both = [r for r in rows if "between_readers" in r]
    disagreements = []
    for r in rows:
        for n in names:
            for c, v in (r["readers"].get(n, {}).get("verdicts") or {}).items():
                if v["verdict"] == "disagree":
                    disagreements.append({"token": r["token"], "cohort": r["cohort"], "stratum": r["stratum"], "check": c, "reader": n, "seen": v, "tables": r["tables"]})
    out = {
        "made_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "snapshot_utc": sample["snapshot_utc"], "definition": sample["definition"], "seed": sample["seed"],
        "tokens_drawn": len(rows),
        "readers": {n: {**readings[n]["meta"], "tokens_read": sum(1 for r in rows if r["readers"].get(n, {}).get("read"))} for n in names},
        "sol_price": {"source": "Binance SOLUSDT hourly close; Kraken SOLUSD hourly close beside it", "largest_gap_between_the_two": px.spread()},
        "between_readers": {
            "tokens_read_by_both": len(both), "measurements_compared": sum(r["between_readers"]["compared"] for r in both),
            "measurements_that_differ": sum(len(r["between_readers"]["differ"]) for r in both), "tokens_with_a_difference": sum(1 for r in both if r["between_readers"]["differ"]),
        },
        "against_the_tables": {"combined": tally_combined(rows), **{n: tally(rows, n) for n in names}},
        "by_stratum": strata,
        "disagreements": disagreements,
        "tokens": rows,
        "explorer": EXPLORER,
    }
    Path(a.out).write_text(json.dumps(out, indent=1, default=lambda o: None if isinstance(o, float) and math.isnan(o) else str(o)) + "\n")
    print(f"{len(rows)} tokens; read by {', '.join(f'{n}: {out['readers'][n]['tokens_read']}' for n in names)}")
    b = out["between_readers"]
    print(f"between readers: {b['measurements_compared']} measurements on {b['tokens_read_by_both']} tokens, {b['measurements_that_differ']} differ ({b['tokens_with_a_difference']} tokens)")
    for n in names:
        for c, t in out["against_the_tables"][n].items():
            if t["agree"] + t["disagree"] + t["not_checked"]:
                ci = t["agreement_ci95"]
                print(f"  reader {n} {c:18s} agree {t['agree']:4d}  disagree {t['disagree']:3d}  not checked {t['not_checked']:3d}" + (f"  ({t['agreement']:.1%}, 95% {ci[0]:.1%} to {ci[1]:.1%})" if t["agreement"] is not None else ""))
    comb = out["against_the_tables"]["combined"]
    for c, t in comb.items():
        print(f"  combined {c:18s} agree {t['agree']:4d}  disagree {t['disagree']:3d}  readers differ {t['readers_differ']:3d}  not checked {t['not_checked']:3d}")
    print(f"{len(disagreements)} disagreements to rule on -> {a.out}")
    if a.record:
        record_check(out, a.out, a.first_reading)
    return 0


NAMES = {"launch": "launch time", "alive_at_snapshot": "alive or not at the snapshot", "alive_at_7_days": "alive or not at 7 days", "end": "the end and its cause"}


def record_check(out: dict, evidence: str, first_reading: str | None) -> None:
    """Check (b)'s entry in the register, by the rule fixed in Amendment 12: passed only if no comparison disagrees."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from longtail import checks

    comb = out["against_the_tables"]["combined"]
    bad = {c: t["disagree"] for c, t in comb.items() if t["disagree"]}
    parts = []
    for c, t in comb.items():
        n = t["agree"] + t["disagree"]
        if not n:
            continue
        lo, hi = t["agreement_ci95"]
        parts.append(f"{NAMES[c]}: {t['agree']} of {n} agree ({lo:.0%} to {hi:.0%})" + (f", {t['readers_differ']} where the readers differ" if t["readers_differ"] else ""))
    rulings = out.get("rulings_file")
    text = (f"{out['tokens_drawn']} tokens drawn at random by stratum from the tables of {out['snapshot_utc'][:10]} (every token counted alive, every way of ending, migrated tokens, "
            f"each launchpad), read from the Solana ledger by two programs written apart ("
            + ", ".join(f"reader {n}: {v['tokens_read']} tokens" for n, v in out["readers"].items()) + "). " + "; ".join(parts) + ". "
            + ("No comparison disagrees." if not bad else "Fails on " + ", ".join(f"{NAMES[c]} ({n})" for c, n in bad.items())
               + "; each case, with the transaction that shows it and a ruling, is in checks/6b_audit_rulings.md.")
            + (f" The first reading (50 tokens, 10 December) is kept in {first_reading}." if first_reading else ""))
    checks.record("b", "failed" if bad else "passed", text,
                  numbers={"tokens_drawn": out["tokens_drawn"], "combined": comb, "between_readers": out["between_readers"]}, evidence=evidence)


if __name__ == "__main__":
    raise SystemExit(main())
