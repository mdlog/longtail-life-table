"""Rehearsal on simulated data: the whole pipeline against a stand-in API with planted outcomes.

    python scripts/rehearse.py OUT_DIR [--tokens 1500]

Writes OUT_DIR/results.json, marked as simulated. It exists for two reasons:
to show on a clean machine that the pipeline rebuilds the same numbers from the
same stored responses, and to give the page something to be laid out against
before real data exists. Its numbers are not findings and are never published
as such: the results file and every figure drawn from it say "simulated".
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from fake_api import ANY_AGE, NOW, SOL, FakeCoinGecko, make_universe  # noqa: E402

from longtail import analysis, pipeline, report  # noqa: E402
from longtail.cg import CoinGecko  # noqa: E402
from longtail.simulate import DAY, TRUTHS  # noqa: E402
from longtail.store import RawStore, build_manifest  # noqa: E402

PADS = (("pump-fun", TRUTHS[0]), ("meteora-dbc", TRUTHS[1]), ("raydium-launchlab", TRUTHS[2]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--tokens", type=int, default=1500)
    ap.add_argument("--boot", type=int, default=300)
    ap.add_argument("--check", default=None, help="compare with this committed results file; exit 1 on any difference")
    ap.add_argument("--write", default=None, help="also write the results to this path (to commit as the reference)")
    args = ap.parse_args()
    out = Path(args.out)
    raw, work = out / "raw", out / "work"
    api = FakeCoinGecko(make_universe(args.tokens, seed=20261210, window_days=60.0, pads=PADS))
    store = RawStore(raw, flush_rows=500)
    cg = CoinGecko(store, api_key="simulated", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    plan = pipeline.Plan(launchpads=[p for p, _ in PADS], windows=[[NOW - 62 * DAY, NOW - 3600.0]], **ANY_AGE)
    res = pipeline.pull(cg, plan, raw, work, round_tag="rehearsal", workers=1, clock=lambda: NOW, log=lambda *_: None)
    store.close()
    plan.snapshot = res["pulled_to"]
    tokens, diag = pipeline.build(raw, plan, {SOL: "SOL"}, work)
    result = analysis.analyse(tokens, {"simulated": True, "snapshot_utc": report._iso(NOW), "planted_survival": {p: {"7": t.survival(7), "30": t.survival(30)} for p, t in PADS}}, n_boot=args.boot)
    result["audit"] = analysis.round_floats(report.audit_summary(diag, {SOL: "SOL"}))
    report.write_results(result, out / "results.json")
    head = result["cells"][result["headline_cell"]]["launchpads"]
    for pad, truth in PADS:
        s7 = head[pad]["survival"]["7"]
        print(f"{pad:18s} n={head[pad]['n']:5d}  S(7d) planted {truth.survival(7):.4f}  rebuilt {s7['survival']:.4f} [{s7['ci_low']:.4f}, {s7['ci_high']:.4f}]")
    print("calls stored:", sum(m["rows"] for m in build_manifest(raw)), "->", out / "results.json")
    if args.write:
        report.write_results(result, args.write)
    if args.check:
        diffs = report.differences(json.loads(Path(args.check).read_text()), result)
        for d in diffs:
            print(d)
        print("rebuilt numbers match the committed file" if not diffs else f"{len(diffs)} differences from {args.check}")
        return 1 if diffs else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
