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
from fake_rpc import FakeNode  # noqa: E402

from longtail import cg as cg_module  # noqa: E402
from longtail import chain, pipeline, report  # noqa: E402
from longtail.cg import CoinGecko  # noqa: E402
from longtail.simulate import DAY, TRUTHS  # noqa: E402
from longtail.store import RawStore, build_manifest  # noqa: E402

PADS = (("pump-fun", TRUTHS[0]), ("meteora-dbc", TRUTHS[1]), ("raydium-launchlab", TRUTHS[2]))


class SimulatedClock:
    """The stand-in API is asked at the simulated time: each response is stamped a millisecond after the one before.

    Without it responses carry the time of the machine running the rehearsal, and any number that
    looks at when a response was fetched would differ from one run to the next."""

    def __init__(self, start: float):
        self.t = start

    def __call__(self):
        from datetime import datetime, timezone

        self.t += 0.001
        return datetime.fromtimestamp(self.t, timezone.utc)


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
    cg_module.utcnow = chain.utcnow = SimulatedClock(NOW)
    universe = make_universe(args.tokens, seed=20261210, window_days=60.0, pads=PADS)
    api = FakeCoinGecko(universe)
    # the stand-in chain: every pump.fun launch of the universe, signed by the mint authority
    node = FakeNode([{"t": t["t0"], "signature": f"sig{m}", "mint": m, "curve": t["curve"], "err": None} for m, t in universe.items() if t["pad"] == "pump-fun"], NOW)
    store = RawStore(raw, flush_rows=500)
    cg = CoinGecko(store, api_key="simulated", per_minute=1e9, client=httpx.Client(transport=api.transport()), sleep=lambda s: None)
    rpc = chain.Rpc(store, url="http://node.simulated", per_second=1e9, sleep=lambda s: None, client=httpx.Client(transport=node.transport()))
    plan = pipeline.Plan(
        launchpads=[p for p, _ in PADS], windows=[[NOW - 62 * DAY, NOW - 3600.0]],
        created_windows=[[(NOW // DAY - 60) * DAY, (NOW // DAY - 1) * DAY]], created_per_day=max(4, args.tokens // 90), **ANY_AGE,
    )
    res = pipeline.pull(cg, plan, raw, work, round_tag="rehearsal", workers=1, clock=lambda: NOW, log=lambda *_: None, rpc=rpc)
    store.close()
    plan.snapshot = res["pulled_to"]
    plan.save(out / "plan.json")
    (out / "quote_assets.json").write_text(json.dumps({"solana": {SOL: "SOL"}, "solana_committed": [SOL]}))
    result, _, _ = report.build_results(raw, out / "plan.json", work, quotes_path=out / "quote_assets.json", manifest_path=out / "no_manifest.json", n_boot=args.boot)
    planted = {p: {"7": t.survival(7), "30": t.survival(30)} for p, t in PADS}
    for block in (result, result["pump_fun_all_launches"]):
        block["meta"].update({"simulated": True, "planted_survival": planted})
    report.write_results(result, out / "results.json")
    head = result["cells"][result["headline_cell"]]["launchpads"]
    for pad, truth in PADS:
        s7 = head[pad]["survival"]["7"]
        print(f"{pad:18s} n={head[pad]['n']:5d}  S(7d) planted {truth.survival(7):.4f}  rebuilt {s7['survival']:.4f} [{s7['ci_low']:.4f}, {s7['ci_high']:.4f}]")
    c = result["pump_fun_all_launches"]
    c7 = c["cells"][c["headline_cell"]]["all"]["survival"]["7"]
    print(f"{'pump-fun, chain list':18s} n={c['meta']['tokens']:5d}  S(7d) planted {PADS[0][1].survival(7):.4f}  rebuilt {c7['survival']:.4f} [{c7['ci_low']:.4f}, {c7['ci_high']:.4f}]")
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
