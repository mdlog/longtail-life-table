"""Check (b): 50 tokens drawn at random, verified against the chain by transaction signature.

For each drawn token the worksheet lists what the pipeline says (launch time,
status, end time, cause) next to what Solana RPC says, with the signatures to
open on a block explorer:

* launch   - block time of the first transaction of the token's launch pool,
             against the launch time taken from CoinGecko (agree within 10 s);
* status   - is there a successful transaction on any of the token's pools in
             the last silence window before the snapshot? For tokens still on
             a pump.fun curve, do the curve's real reserves clear the floor?
* end      - for "trading stopped": the next successful transaction on the
             pool after the recorded last trade is at least one window later
             (or there is none).

Anything that cannot be checked automatically is listed as such, with its
explorer links, and counted separately from agreements and disagreements.
"""

from __future__ import annotations

import base64

import numpy as np
import pandas as pd

from .chain import Rpc
from .probe import decode_bonding_curve

EXPLORER = "https://solscan.io"
DAY = 86_400.0


def draw(head: pd.DataFrame, k: int = 50, seed: int = 20261210) -> pd.DataFrame:
    """k tokens at random from the analysed set (headline cell), reproducibly."""
    head = head.sort_values("token", kind="mergesort").reset_index(drop=True)
    idx = np.sort(np.random.default_rng(seed).choice(len(head), size=min(k, len(head)), replace=False))
    return head.iloc[idx].reset_index(drop=True)


def signatures(rpc: Rpc, address: str, *, max_pages: int = 30) -> list[dict] | None:
    """Every signature of an address, newest first, or None if it has more than max_pages * 1000."""
    out, before = [], None
    for _ in range(max_pages):
        cfg = {"limit": 1000, "commitment": "finalized"}
        if before:
            cfg["before"] = before
        page = rpc.call("getSignaturesForAddress", [address, cfg], kind="handcheck_signatures") or []
        out += page
        if len(page) < 1000:
            return out
        before = page[-1]["signature"]
    return None


def check_token(rpc: Rpc, row: dict, diag: dict, snapshot: float, floor_units: float, silence_s: float = DAY) -> dict:
    """One worksheet row. `floor_units`: the liquidity floor expressed in SOL at the snapshot price."""
    pool = diag["pool"]
    res = {
        "token": row["token"], "launchpad": row["launchpad"], "pool": pool,
        "pipeline": {"launch": row["t0"], "ended": bool(row["ended"]), "cause": row["cause"], "end": row["t0"] + row["duration_days"] * DAY if row["ended"] else None},
        "links": {"token": f"{EXPLORER}/token/{row['token']}", "pool": f"{EXPLORER}/account/{pool}"},
        "checks": {},
    }
    sigs = signatures(rpc, pool)
    if sigs is None:
        res["checks"]["launch"] = {"verdict": "not_checked", "why": "more than 30,000 transactions on the launch pool"}
        return res
    ok = [s for s in sigs if s.get("err") is None and s.get("blockTime")]
    if not ok:
        res["checks"]["launch"] = {"verdict": "not_checked", "why": "no transactions returned for the launch pool"}
        return res
    first = ok[-1]
    res["links"]["creation_tx"] = f"{EXPLORER}/tx/{first['signature']}"
    diff = first["blockTime"] - row["t0"]
    res["checks"]["launch"] = {"verdict": "agree" if abs(diff) <= 10 else "disagree", "onchain": first["blockTime"], "difference_s": diff, "signature": first["signature"]}

    recent = [s for s in ok if snapshot - silence_s < s["blockTime"] <= snapshot]
    still_on_curve = row["launchpad"] == "pump-fun" and not diag.get("migrated")
    if still_on_curve:
        acct = rpc.call("getAccountInfo", [pool, {"encoding": "base64", "commitment": "confirmed"}], kind="handcheck_account")
        value = (acct or {}).get("value")
        if value:
            curve = decode_bonding_curve(base64.b64decode(value["data"][0]))
            units = curve["real_quote_reserves"] / 1e9
            alive_onchain = bool(recent) and units >= floor_units and not curve["complete"]
            alive_pipeline = not row["ended"]
            res["checks"]["status"] = {
                "verdict": "agree" if alive_onchain == alive_pipeline else "disagree",
                "onchain_alive": alive_onchain, "curve_units": units, "transactions_in_last_window": len(recent), "complete": curve["complete"],
            }
        else:
            res["checks"]["status"] = {"verdict": "not_checked", "why": "curve account closed"}
    else:
        res["checks"]["status"] = {"verdict": "not_checked", "why": "liquidity sits in a DEX pool; compare vault balance on the explorer", "transactions_in_last_window_on_launch_pool": len(recent)}

    if row["ended"] and row["cause"] == "trading_stopped" and still_on_curve:
        end = res["pipeline"]["end"]
        after = sorted(s["blockTime"] for s in ok if s["blockTime"] > end + 2)
        gap = (after[0] - end) if after else None
        res["checks"]["end"] = {"verdict": "agree" if gap is None or gap >= silence_s else "disagree", "next_transaction_after_s": gap}
    elif row["ended"] and row["cause"] == "never_reached_floor" and still_on_curve and "status" in res["checks"] and "curve_units" in res["checks"]["status"]:
        s = res["checks"]["status"]
        res["checks"]["end"] = {"verdict": "agree" if s["curve_units"] < floor_units and not s["complete"] else "disagree", "curve_units_now": s["curve_units"]}
    else:
        res["checks"]["end"] = {"verdict": "not_checked", "why": "needs the explorer: open the links"}
    return res


def summarise(rows: list[dict]) -> dict:
    out = {"tokens": len(rows)}
    for name in ("launch", "status", "end"):
        verdicts = [r["checks"].get(name, {}).get("verdict", "not_checked") for r in rows]
        agree, disagree = verdicts.count("agree"), verdicts.count("disagree")
        out[name] = {
            "agree": agree, "disagree": disagree, "not_checked": verdicts.count("not_checked"),
            "agreement_rate": agree / (agree + disagree) if agree + disagree else None,
            "disagreements": [r["token"] for r, v in zip(rows, verdicts) if v == "disagree"],
        }
    return out
