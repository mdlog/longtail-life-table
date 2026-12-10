"""Command line entry point: `longtail <command>`."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DATA = Path(os.environ.get("LONGTAIL_DATA", "data"))
RAW = DATA / "raw"
WORK = DATA / "work"


def _store(flush_rows: int = 200, flush_seconds: float = 120.0):
    from .store import RawStore

    return RawStore(RAW, flush_rows=flush_rows, flush_seconds=flush_seconds)


BUDGET_CAP = 480_000  # hackathon key: 500k calls; keep 20k in reserve


def _budget():
    from .cg import Budget

    return Budget(WORK / "budget.json", cap=BUDGET_CAP)


def _client_factory(store):
    """Builds the API client from the current .env; paid calls are counted against the budget."""
    from .cg import CoinGecko, load_env_file

    def make():
        load_env_file()
        key = os.environ.get("COINGECKO_API_KEY") or None
        return CoinGecko(
            store,
            api_key=key,
            demo_key=os.environ.get("COINGECKO_DEMO_API_KEY") or None,
            budget=_budget() if key else None,
        )

    return make


def cmd_poll(args) -> int:
    from .poller import run

    store = _store(flush_rows=60, flush_seconds=300.0)
    print(f"polling new pools on {args.network} every {args.interval:.0f}s", flush=True)
    run(store, _client_factory(store), DATA / "recorder" / "poller", args.network, args.interval, args.max_pages, args.max_cycles)
    return 0


def cmd_stream(args) -> int:
    import time

    from .cg import load_env_file
    from .ws_recorder import run

    load_env_file()
    while not os.environ.get("COINGECKO_API_KEY"):
        if not args.wait_for_key:
            print("COINGECKO_API_KEY is not set; the OnchainNewToken stream needs an Analyst key", file=sys.stderr)
            return 2
        time.sleep(30)
        load_env_file()
    budget = _budget()
    pending = {"n": 0}

    def on_frame():
        # The stream is billed at 0.1 credit per message; book it in batches of 100.
        pending["n"] += 1
        if pending["n"] >= 100:
            budget.record("ws_onchain_new_token", 200, credits=0.1 * pending["n"])
            pending["n"] = 0

    print(f"recording the OnchainNewToken stream for {args.network}", flush=True)
    run(_store(flush_rows=500, flush_seconds=60.0), os.environ["COINGECKO_API_KEY"], DATA / "recorder" / "stream", args.network, on_frame=on_frame)
    return 0


def cmd_panel(args) -> int:
    from .cg import load_env_file
    from .chain import Rpc
    from .panel import run

    load_env_file()
    store = _store(flush_rows=50, flush_seconds=120.0)
    print("on-chain panel: re-reading recorded pump.fun curves at fixed ages", flush=True)
    run(store, Rpc(store, per_second=1.0), RAW, DATA / "recorder" / "panel", max_cycles=args.max_cycles)
    return 0


def cmd_probe(args) -> int:
    from .chain import Rpc
    from .probe import run_all

    store = _store()
    cg = _client_factory(store)()
    if cg.tier != "pro":
        print("the probe needs the Analyst key: megafilter, trades/range and liquidity_events are Analyst-only", file=sys.stderr)
        return 2
    try:
        report = run_all(cg, Rpc(store), RAW, args.out)
    finally:
        store.close()
    print(f"probe written to {args.out}; credits used so far: {report.get('credits_used_so_far')}")
    return 0


def cmd_manifest(args) -> int:
    from .store import build_manifest

    manifest = build_manifest(RAW)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    rows = sum(m["rows"] for m in manifest)
    print(f"{len(manifest)} part files, {rows} rows -> {out}")
    return 0


def cmd_verify(args) -> int:
    from .store import verify

    manifest = json.loads(Path(args.manifest).read_text()) if args.manifest else None
    res = verify(RAW, manifest)
    print(f"{res['files']} part files, {res['rows']} rows checked, {len(res['problems'])} problems")
    for p in res["problems"][:50]:
        print("  " + p)
    return 1 if res["problems"] else 0


def cmd_check_sim(args) -> int:
    from .simulate import run_check, verdict

    report = run_check(args.tokens, args.replications, seed=args.seed)
    problems = verdict(report)
    report["passed"] = not problems
    report["problems"] = problems
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    c = report["classifier"]
    print(f"classifier: {c['mismatches']} mismatches in {c['tokens']} synthetic tokens")
    for name, entry in report["launchpads"].items():
        for h, row in entry["survival"].items():
            print(
                f"{name} S({h}): planted {row['planted']:.4f}  estimated {row['mean_estimate']:.4f}  "
                f"95% interval covered truth {row['ci95_coverage']:.1%}"
            )
    print("PASS" if not problems else "FAIL: " + "; ".join(problems))
    return 0 if not problems else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="longtail")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("poll", help="stopgap: record the new-pools list (works without a key)")
    p.add_argument("--network", default="solana")
    p.add_argument("--interval", type=float, default=20.0)
    p.add_argument("--max-pages", type=int, default=None, help="default: 1 without a key, 5 with one")
    p.add_argument("--max-cycles", type=int, default=None)
    p.set_defaults(fn=cmd_poll)

    p = sub.add_parser("stream", help="record the OnchainNewToken WebSocket stream (Analyst key)")
    p.add_argument("--network", default="solana")
    p.add_argument("--wait-for-key", action="store_true", help="idle until the key appears in .env, then start")
    p.set_defaults(fn=cmd_stream)

    p = sub.add_parser("panel", help="check: re-read recorded pump.fun curves on-chain at fixed ages")
    p.add_argument("--max-cycles", type=int, default=None)
    p.set_defaults(fn=cmd_panel)

    p = sub.add_parser("probe", help="step 2: record what the API can and cannot do (Analyst key)")
    p.add_argument("--out", default="probe/probe.json")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("manifest", help="write the hash manifest of the raw store")
    p.add_argument("--out", default="data/manifest/raw_manifest.json")
    p.set_defaults(fn=cmd_manifest)

    p = sub.add_parser("verify", help="re-hash the raw store, optionally against a manifest")
    p.add_argument("--manifest", default=None)
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("check-sim", help="check 6d: recover a planted survival rate from simulated histories")
    p.add_argument("--tokens", type=int, default=10_000, help="tokens per synthetic launchpad")
    p.add_argument("--replications", type=int, default=200)
    p.add_argument("--seed", type=int, default=20261210)
    p.add_argument("--out", default="checks/6d_simulation.json")
    p.set_defaults(fn=cmd_check_sim)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
