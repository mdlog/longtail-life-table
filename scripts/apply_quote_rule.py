"""Apply METHODS Amendment 1 once: which quote assets of launch pools count as real liquidity.

Reads the launch lists already in the raw store, looks every quote asset up
once (tokens/multi, stored like every other response), and applies the rule:
an asset counts if CoinGecko lists it as a coin and it was not itself launched
on a launchpad. Writes the decisions, with the stored response behind each,
to probe/quote_rule.json and the additions to config/quote_assets.json.

    python scripts/apply_quote_rule.py --launchpads pump-fun,meteora-dbc,...
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from longtail import pipeline  # noqa: E402
from longtail.adapters import parse_ts  # noqa: E402
from longtail.cli import RAW, _client_factory, _store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--launchpads", required=True)
    ap.add_argument("--out", default="probe/quote_rule.json")
    ap.add_argument("--config", default="config/quote_assets.json")
    args = ap.parse_args()
    pads = set(args.launchpads.split(","))

    first: dict[str, tuple] = {}
    for meta, body, _, _ in pipeline._raw(RAW, "megafilter"):
        if meta.get("stage") != "enumerate":
            continue
        for p in json.loads(body).get("data", []):
            dex = p["relationships"]["dex"]["data"]["id"]
            if dex not in pads:
                continue
            token = p["relationships"]["base_token"]["data"]["id"].split("_", 1)[1]
            quote = p["relationships"]["quote_token"]["data"]["id"].split("_", 1)[1]
            key = (parse_ts(p["attributes"]["pool_created_at"]), p["attributes"]["address"])
            if token not in first or key < first[token][0]:
                first[token] = (key, dex, quote)
    by_quote = Counter(q for _, _, q in first.values())
    by_quote_pad: dict[str, Counter] = {}
    for _, dex, q in first.values():
        by_quote_pad.setdefault(q, Counter())[dex] += 1

    cfg = json.loads(Path(args.config).read_text())
    committed = set(cfg["solana_committed"])
    todo = sorted(q for q in by_quote if q not in committed)
    store = _store()
    cg = _client_factory(store)()
    seen: dict[str, dict] = {}
    try:
        for i in range(0, len(todo), 50):
            part = todo[i:i + 50]
            r = cg.get(f"/onchain/networks/solana/tokens/multi/{','.join(part)}", {}, kind="tokens_multi", meta={"stage": "quote_rule", "tokens": part})
            if not r.ok:
                print(f"lookup failed: HTTP {r.status}", file=sys.stderr)
                return 1
            for tok in r.json().get("data", []):
                a = tok["attributes"]
                seen[a["address"]] = {"symbol": a.get("symbol"), "name": a.get("name"), "coingecko_coin_id": a.get("coingecko_coin_id"), "launchpad_details": a.get("launchpad_details"), "call": r.ref.call_id}
    finally:
        store.close()
        cg.close()

    total = sum(by_quote.values())
    rows, added = [], {}
    for q, n in by_quote.most_common():
        if q in committed:
            rows.append({"quote": q, "symbol": cfg["solana"].get(q), "launch_tokens": n, "share": round(n / total, 6), "decision": "counted: one of the six first listed", "by_launchpad": dict(by_quote_pad[q])})
            continue
        s = seen.get(q)
        if s is None:
            decision, ok = "not counted: CoinGecko returned no record for this asset", False
        elif not s["coingecko_coin_id"]:
            decision, ok = "not counted: not listed by CoinGecko as a coin", False
        elif s["launchpad_details"]:
            decision, ok = "not counted: itself launched on a launchpad", False
        else:
            decision, ok = "counted: listed as a coin and not a launchpad launch", True
        if ok:
            added[q] = s["symbol"]
        rows.append({"quote": q, **({k: s[k] for k in ("symbol", "name", "coingecko_coin_id", "call")} if s else {}), "launched_on_a_launchpad": bool(s and s["launchpad_details"]), "launch_tokens": n, "share": round(n / total, 6), "decision": decision, "by_launchpad": dict(by_quote_pad[q])})
    report = {
        "rule": "METHODS.md, Amendment 1",
        "launch_tokens_examined": total,
        "launchpads": sorted(pads),
        "quote_assets_seen": len(by_quote),
        "added": added,
        "share_of_launches_paired_with_a_counted_asset": round(sum(n for q, n in by_quote.items() if q in committed or q in added) / total, 6),
        "share_with_the_six_first_listed": round(sum(n for q, n in by_quote.items() if q in committed) / total, 6),
        "assets": rows,
    }
    Path(args.out).write_text(json.dumps(report, indent=1) + "\n")
    cfg["solana"] = {**{q: cfg["solana"][q] for q in cfg["solana_committed"]}, **dict(sorted(added.items()))}
    cfg["_comment_added"] = f"Assets after the first six were added by the rule of Amendment 1, applied once; the evidence for each is in {args.out}."
    Path(args.config).write_text(json.dumps(cfg, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("launch_tokens_examined", "quote_assets_seen", "added", "share_of_launches_paired_with_a_counted_asset", "share_with_the_six_first_listed")}, indent=1))
    for r in rows[:25]:
        print(f"  {r['launch_tokens']:>7} {r['share']:.4f} {str(r.get('symbol')):12s} {r['decision']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
