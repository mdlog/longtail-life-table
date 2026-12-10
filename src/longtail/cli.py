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


def cmd_poll(args) -> int:
    from .cg import CoinGecko
    from .poller import run

    store = _store(flush_rows=60, flush_seconds=300.0)
    cg = CoinGecko.from_env(store)
    # Without a key the API serves page 1 only (20 newest pools, 60 s shared cache),
    # so the keyless record is a time-based sample of launches, not a full list.
    max_pages = args.max_pages or (1 if cg.tier == "keyless" else 5)
    print(
        f"polling new pools on {args.network} via the {cg.tier} API every {args.interval:.0f}s, "
        f"up to {max_pages} page(s) per cycle",
        flush=True,
    )
    run(store, cg, DATA / "recorder" / "poller", args.network, args.interval, max_pages, args.max_cycles)
    return 0


def cmd_stream(args) -> int:
    from .cg import load_env_file
    from .ws_recorder import run

    load_env_file()
    key = os.environ.get("COINGECKO_API_KEY")
    if not key:
        print("COINGECKO_API_KEY is not set; the OnchainNewToken stream needs an Analyst key", file=sys.stderr)
        return 2
    run(_store(flush_rows=500, flush_seconds=60.0), key, DATA / "recorder" / "stream", args.network)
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
    p.set_defaults(fn=cmd_stream)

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
