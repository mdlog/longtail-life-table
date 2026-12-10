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

    # Kept beside the plan, in git: the count of API credits used is part of the record.
    return Budget(Path("snapshot") / "budget.json", cap=BUDGET_CAP)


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


def cmd_plan(args) -> int:
    from datetime import datetime, timezone

    from .pipeline import Plan

    def ts(day: str) -> float:
        return datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()

    start, end = ts(args.start), ts(args.end)
    hours = sorted(int(h) for h in args.hours.split(",")) if args.hours else list(range(24))
    windows = [[d + h * 3600.0, d + (h + 1) * 3600.0] for d in range(int(start), int(end), 86_400) for h in hours]
    per = {k: (None if v == "all" else int(v)) for k, v in (kv.split("=") for kv in args.per_day.split(","))} if args.per_day else {}
    plan = Plan(launchpads=args.launchpads.split(","), windows=windows, per_stratum=per, seed=args.seed)
    plan.save(args.out)
    print(f"{len(windows)} launch windows x {len(plan.launchpads)} launchpads -> {args.out}")
    return 0


def cmd_pull(args) -> int:
    import time
    from datetime import datetime, timezone

    from .pipeline import Plan, pull
    from .store import build_manifest

    store = _store(flush_rows=200, flush_seconds=120.0)
    cg = _client_factory(store)()
    if cg.tier != "pro":
        print("pulling needs the Analyst key in .env", file=sys.stderr)
        return 2
    plan = Plan.load(args.plan)
    tag = args.round or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        out = pull(cg, plan, RAW, WORK, round_tag=tag, workers=args.workers)
    finally:
        store.close()
    plan.snapshot, plan.raw_until = out["pulled_to"], time.time()
    plan.save(args.plan)
    manifest = build_manifest(RAW)
    Path("snapshot").mkdir(exist_ok=True)
    Path("snapshot/raw_manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    print(f"round {tag}: cohort {out['cohort']}, sample {out['sample']}; credits used so far {cg.budget.credits:.0f}; manifest {len(manifest)} files")
    return 0


def cmd_build(args) -> int:
    from .report import build_results, differences, write_results

    result, tokens, diag = build_results(RAW, args.plan, WORK, n_boot=args.boot)
    if args.check:
        committed = json.loads(Path(args.out).read_text())
        diffs = differences(committed, result)
        for d in diffs:
            print(d)
        print("rebuilt results match the committed file" if not diffs else f"{len(diffs)} differences (first 40 shown)")
        return 1 if diffs else 0
    WORK.mkdir(parents=True, exist_ok=True)
    tokens.to_parquet(WORK / "tokens.parquet", index=False)
    diag.to_parquet(WORK / "token_diagnostics.parquet", index=False)
    write_results(result, args.out)
    # one line per snapshot: the run history shown on the page
    hist = Path(args.out).parent / "history.jsonl"
    lines = hist.read_text().splitlines() if hist.exists() else []
    head = result["cells"][result["headline_cell"]]["launchpads"]
    entry = {
        "snapshot_utc": result["meta"]["snapshot_utc"],
        "tokens": result["meta"]["tokens"],
        "alive_7d": {k: v["survival"]["7"].get("survival") for k, v in head.items()},
        "alive_30d": {k: v["survival"]["30"].get("survival") for k, v in head.items()},
    }
    lines = [l for l in lines if json.loads(l)["snapshot_utc"] != entry["snapshot_utc"]] + [json.dumps(entry, sort_keys=True)]
    hist.write_text("\n".join(lines) + "\n")
    print(f"{result['meta']['tokens']} tokens -> {args.out}")
    return 0


def cmd_site(args) -> int:
    from .page import write_site

    index = write_site(args.out, repo_url=args.repo_url or os.environ.get("LONGTAIL_REPO_URL"))
    print(f"page written to {index}")
    return 0


def cmd_trace(args) -> int:
    import pandas as pd

    from .store import read_rows

    diag = pd.read_parquet(WORK / "token_diagnostics.parquet")
    tokens = pd.read_parquet(WORK / "tokens.parquet")
    row = diag[diag["token"] == args.token]
    if row.empty:
        print("token not in the analysed set", file=sys.stderr)
        return 1
    print(row.drop(columns=["calls"]).iloc[0].to_string())
    print(tokens[tokens["token"] == args.token][["floor_usd", "silence_h", "anomalous_included", "ended", "duration_days", "cause"]].to_string(index=False))
    calls = set(row.iloc[0]["calls"])
    t = read_rows(RAW, columns=["call_id", "fetched_at", "kind", "url", "params", "body_sha256"])
    for r in t.to_pylist():
        if r["call_id"] in calls:
            print(r["fetched_at"].isoformat(), r["kind"], r["url"], r["params"][:80], r["body_sha256"][:16])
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

    p = sub.add_parser("plan", help="write the launch windows and sample sizes (after the probe, before outcomes)")
    p.add_argument("--start", required=True, help="first launch day, UTC, YYYY-MM-DD")
    p.add_argument("--end", required=True, help="day after the last launch day")
    p.add_argument("--hours", default=None, help="UTC hours of each day to list, e.g. 3,11,19; default all")
    p.add_argument("--launchpads", required=True, help="CoinGecko DEX ids, comma-separated")
    p.add_argument("--per-day", default=None, help="tokens per launch day by launchpad, e.g. pump-fun=800,meteora-dbc=all")
    p.add_argument("--seed", type=int, default=20261210)
    p.add_argument("--out", default="snapshot/plan.json")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("pull", help="fetch one round: list launches, refresh status, pull histories (Analyst key)")
    p.add_argument("--plan", default="snapshot/plan.json")
    p.add_argument("--round", default=None, help="label of this round; default today's UTC date")
    p.add_argument("--workers", type=int, default=8)
    p.set_defaults(fn=cmd_pull)

    p = sub.add_parser("build", help="rebuild the token table and results from the raw store (no key needed)")
    p.add_argument("--plan", default="snapshot/plan.json")
    p.add_argument("--out", default="results/results.json")
    p.add_argument("--boot", type=int, default=2000)
    p.add_argument("--check", action="store_true", help="compare with the committed results instead of writing; exit 1 on any difference")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("site", help="build the public page from results/ and checks/")
    p.add_argument("--out", default="site")
    p.add_argument("--repo-url", default=None)
    p.set_defaults(fn=cmd_site)

    p = sub.add_parser("trace", help="show a token's outcome and the stored responses it came from")
    p.add_argument("token")
    p.set_defaults(fn=cmd_trace)

    p = sub.add_parser("manifest", help="write the hash manifest of the raw store")
    p.add_argument("--out", default="snapshot/raw_manifest.json")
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
