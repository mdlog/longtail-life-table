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
    # LONGTAIL_BUDGET_CAP moves the cap for one process: the final round may use the reserve (Amendment 11).
    return Budget(Path("snapshot") / "budget.json", cap=int(os.environ.get("LONGTAIL_BUDGET_CAP") or BUDGET_CAP))


def _client_factory(store):
    """Builds the API client from the current .env; paid calls are counted against the budget."""
    from .cg import CoinGecko, load_env_file

    def make():
        load_env_file()
        key = os.environ.get("COINGECKO_API_KEY") or None
        # LONGTAIL_RPM lowers the pace of one process when several share the key's 500 calls a minute.
        rpm = os.environ.get("LONGTAIL_RPM")
        return CoinGecko(
            store,
            api_key=key,
            demo_key=os.environ.get("COINGECKO_DEMO_API_KEY") or None,
            budget=_budget() if key else None,
            per_minute=float(rpm) if rpm else None,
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

    import time

    store = _store()
    cg = _client_factory(store)()
    while cg.tier != "pro" and args.wait_for_key:
        time.sleep(30)
        cg.close()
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

    windows = []
    if args.start:
        start, end = ts(args.start), ts(args.end)
        if args.hours:
            hours = sorted(int(h) for h in args.hours.split(","))
            windows = [[d + h * 3600.0, d + (h + 1) * 3600.0] for d in range(int(start), int(end), 86_400) for h in hours]
        else:
            windows = [[start, end]]
    created = []
    if args.created_start:
        # Whole UTC days, in chunks the node can be asked for side by side; days not yet over get a window each.
        a, end = ts(args.created_start), ts(args.created_end)
        today = (datetime.now(timezone.utc).timestamp() // 86_400) * 86_400
        while a < end:
            b = min(a + (args.created_chunk_days * 86_400 if a + 86_400 < today else 86_400), end, today if a < today else end)
            created.append([a, b])
            a = b
    per = {k: (None if v == "all" else int(v)) for k, v in (kv.split("=") for kv in args.per_day.split(","))} if args.per_day else {}
    slices = {k: float(v) for k, v in (kv.split("=") for kv in args.slice.split(","))} if args.slice else {}
    plan = Plan(
        launchpads=args.launchpads.split(",") if args.launchpads else [], windows=windows, per_stratum=per, seed=args.seed,
        created_windows=created, created_per_day=args.created_per_day, list_slice_s=slices,
    )
    plan.save(args.out)
    print(f"{len(windows)} listed launch windows x {len(plan.launchpads)} launchpads; {len(created)} chain windows at {plan.created_per_day} a day -> {args.out}")
    return 0


def cmd_pull(args) -> int:
    import time
    from datetime import datetime, timezone

    from .cg import load_env_file
    from .chain import Rpc
    from .pipeline import STAGES, Plan, pull
    from .store import build_manifest, unreadable_parts

    # Before any credit is spent: a part file that cannot be read stops the round later on, after the
    # lists have been paid for (13 Dec 2026, after the power cut of the day before).
    bad = unreadable_parts(RAW)
    if bad:
        print("stored part files that cannot be read; move them out of the store, the round then asks again for what they held:", file=sys.stderr)
        for path in bad:
            print(f"  {path}", file=sys.stderr)
        return 2
    stages = tuple(args.stages.split(",")) if args.stages else STAGES
    if set(stages) - set(STAGES):
        print(f"unknown stage; choose from {', '.join(STAGES)}", file=sys.stderr)
        return 2
    store = _store(flush_rows=200, flush_seconds=120.0)
    cg = _client_factory(store)()
    if cg.tier != "pro" and set(stages) & {"lists", "outcomes"}:
        print("pulling needs the Analyst key in .env", file=sys.stderr)
        return 2
    load_env_file()
    plan = Plan.load(args.plan)
    rpc = Rpc(store, per_second=args.rps) if plan.created_windows and "created" in stages else None
    tag = args.round or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    named = frozenset(json.loads(Path(args.full_tokens).read_text())["tokens"]) if args.full_tokens else frozenset()
    try:
        out = pull(cg, plan, RAW, WORK, round_tag=tag, workers=args.workers, rpc=rpc, stages=stages, full=args.full, full_tokens=named, full_unpulled=args.full_unpulled)
    finally:
        store.close()
    if out["pulled_to"] is None:
        print(f"stages {','.join(stages)}: listed cohort {out['cohort']}, sample {out['sample']}, chain sample {out['created_sample']}")
        return 0
    plan = Plan.load(args.plan)
    plan.snapshot, plan.raw_until, plan.full_history = out["pulled_to"], time.time(), bool(args.full)
    plan.save(args.plan)
    manifest = build_manifest(RAW)
    Path("snapshot").mkdir(exist_ok=True)
    Path("snapshot/raw_manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    print(f"round {tag}: listed cohort {out['cohort']}, sample {out['sample']}, chain sample {out['created_sample']}; credits used so far {cg.budget.credits:.0f}; manifest {len(manifest)} files")
    if out["stopped"]:
        print(f"ROUND {tag} STOPPED EARLY ({out['stopped']}): the tokens it did not reach are left out of the build and counted there", file=sys.stderr)
    return 0


def cmd_list(args) -> int:
    """Record the launch lists that are about to age out of the pool list (fetching only)."""
    import time

    from .pipeline import LIST_MAX_AGE_S, LIST_MIN_AGE_S, list_launches

    now = time.time()
    start = now - (args.max_age_days * 86400.0 if args.max_age_days else LIST_MAX_AGE_S)
    end = now - (args.min_age_days * 86400.0 if args.min_age_days is not None else LIST_MIN_AGE_S)
    store = _store()
    cg = _client_factory(store)()
    try:
        stats = list_launches(cg, args.dexes.split(","), start, end, WORK, workers=args.workers)
    finally:
        store.close()
        cg.close()
    print(json.dumps(stats))
    return 0


TABLES = Path("snapshot") / "tables_manifest.json"


def cmd_build(args) -> int:
    """Stored responses -> token tables -> results. With --tables, only the second step, from tables given."""
    from .report import build_results, differences, results_from_tables, tables_manifest, write_results

    if args.tables:
        result, tokens, diag = results_from_tables(args.tables, args.plan, n_boot=args.boot)
    else:
        result, tokens, diag = build_results(RAW, args.plan, WORK, n_boot=args.boot)
    if args.check:
        committed = json.loads(Path(args.out).read_text())
        diffs = differences(committed, result)
        for d in diffs:
            print(d)
        print("rebuilt results match the committed file" if not diffs else f"{len(diffs)} differences (first 40 shown)")
        if not args.tables and TABLES.exists():
            # the first step too: the tables rebuilt from the stored responses against the hashes in git
            now, then = tables_manifest(WORK / "tables"), json.loads(TABLES.read_text())
            changed = sorted(k for k in set(now) | set(then) if now.get(k, {}).get("sha256") != then.get(k, {}).get("sha256"))
            print("rebuilt token tables match the hashes in git" if not changed else f"token tables differ from the hashes in git: {', '.join(changed)}")
            return 1 if diffs or changed else 0
        return 1 if diffs else 0
    WORK.mkdir(parents=True, exist_ok=True)
    tokens.to_parquet(WORK / "tokens.parquet", index=False)
    diag.to_parquet(WORK / "token_diagnostics.parquet", index=False)
    write_results(result, args.out)
    if not args.tables:
        TABLES.parent.mkdir(exist_ok=True)
        TABLES.write_text(json.dumps(tables_manifest(WORK / "tables"), indent=1, sort_keys=True) + "\n")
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
    chain = result.get("pump_fun_all_launches")
    if chain:
        alive = chain["cells"][chain["headline_cell"]]["all"]["survival"]
        entry["pump_fun_all_launches"] = {"tokens": chain["meta"]["tokens"], "alive_7d": alive["7"].get("survival"), "alive_30d": alive["30"].get("survival")}
    lines = [l for l in lines if json.loads(l)["snapshot_utc"] != entry["snapshot_utc"]] + [json.dumps(entry, sort_keys=True)]
    hist.write_text("\n".join(lines) + "\n")
    print(f"{result['meta']['tokens']} tokens -> {args.out}")
    return 0


def cmd_site(args) -> int:
    from .page import write_site

    index = write_site(args.out, repo_url=args.repo_url or os.environ.get("LONGTAIL_REPO_URL"))
    print(f"page written to {index}")
    return 0


def cmd_readme(args) -> int:
    from .readme import update_readme

    changed = update_readme(args.file, page_url=args.page_url or os.environ.get("LONGTAIL_PAGE_URL"))
    print(f"{args.file}: status section {'rewritten' if changed else 'already current'}")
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


def _one_cohort(t, cohort: str | None):
    """Rows of one cohort; with none named, one row per token (the chain cohort's where a token is in both)."""
    if "cohort" not in t:
        return t
    if cohort and (t["cohort"] == cohort).any():
        return t[t["cohort"] == cohort]
    keys = [k for k in ("token", "floor_usd", "silence_h", "anomalous_included") if k in t]
    return t.sort_values("cohort", kind="mergesort").drop_duplicates(keys, keep="first")


def _headline_tokens(cohort: str | None = None):
    import pandas as pd

    t = _one_cohort(pd.read_parquet(WORK / "tokens.parquet"), cohort)
    return t[(t.floor_usd == 5000) & (t.silence_h == 24) & ~t.anomalous_included].reset_index(drop=True)


def _diagnostics(cohort: str | None = None):
    import pandas as pd

    return _one_cohort(pd.read_parquet(WORK / "token_diagnostics.parquet"), cohort).reset_index(drop=True)


def cmd_check(args) -> int:
    """Run one of the checks and write its entry in the register."""
    from datetime import datetime, timezone

    import pandas as pd

    from . import audit, checks, handcheck, predict
    from .chain import Rpc
    from .cg import load_env_file
    from .pipeline import Plan, parse_cohort

    load_env_file()
    plan = Plan.load(args.plan)
    out_dir = Path("checks")
    store = _store()
    rpc = Rpc(store, per_second=args.rps)
    try:
        if args.which == "a":
            res = audit.coverage_from_chain(RAW, plan, parse_cohort(RAW, plan), rpc, hours=args.hours, seed=plan.seed)
            (out_dir / "6a_coverage.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
            if not res["hours"]:
                print("no hour has both launch lists complete yet", file=sys.stderr)
                return 2
            lo, hi = res["sample_coverage_ci95"]
            tc, (tlo, thi) = res["coverage_of_launches_that_traded"], res["coverage_of_launches_that_traded_ci95"]
            ok = tc is not None and tc >= 0.95 and not res["missing_not_read"]
            checks.record("a", "passed" if ok else "failed",
                f"In {len(res['hours'])} hours drawn at random, Solana shows {res['onchain_creations']:,} pump.fun launches and CoinGecko's pool list carries {res['coingecko_pools']:,} "
                f"({res['count_ratio']:.1%}). Of {res['sampled_creations']:,} of those launches drawn at random, {res['sampled_found_in_coingecko']:,} are in the list ({res['sample_coverage']:.1%}, 95% interval {lo:.1%} to {hi:.1%}). "
                f"Of the ones it misses, {res['missing_that_traded_on_chain']:,} traded on-chain after their creation and {res['missing_never_traded']:,} never did"
                + (f"; {res['missing_not_read']:,} could not be read" if res["missing_not_read"] else "")
                + f". The list claims to carry every launch that traded: it carries {tc:.1%} of them (95% interval {tlo:.1%} to {thi:.1%}). Other launchpads are not counted on-chain.",
                numbers={k: res[k] for k in ("onchain_creations", "coingecko_pools", "count_ratio", "sampled_creations", "sampled_found_in_coingecko", "sample_coverage", "sample_coverage_ci95",
                                             "missing_that_traded_on_chain", "missing_never_traded", "missing_not_read", "coverage_of_launches_that_traded", "coverage_of_launches_that_traded_ci95")},
                evidence="checks/6a_coverage.json")
        elif args.which == "b":
            head, diag = _headline_tokens(), _diagnostics().set_index("token")
            drawn = handcheck.draw(head, args.sample or 50, plan.seed)
            rows = [handcheck.check_token(rpc, r, {"pool": diag.loc[r["token"], "pool"], "migrated": bool(diag.loc[r["token"], "migrated"])}, plan.snapshot, args.floor_sol) for r in drawn.to_dict("records")]
            summ = handcheck.summarise(rows)
            (out_dir / "6b_handcheck.json").write_text(json.dumps({"summary": summ, "tokens": rows}, indent=1, sort_keys=True, default=str) + "\n")
            bad = sum(summ[k]["disagree"] for k in ("launch", "status", "end"))
            checks.record("b", "passed" if bad == 0 else "failed",
                f"{summ['tokens']} tokens drawn at random. Launch time agreed with the creation transaction for {summ['launch']['agree']} and disagreed for {summ['launch']['disagree']}; "
                f"status agreed for {summ['status']['agree']} and disagreed for {summ['status']['disagree']}; the recorded end agreed for {summ['end']['agree']} and disagreed for {summ['end']['disagree']}. "
                f"Not checkable from RPC alone: {summ['launch']['not_checked']} launch times, {summ['status']['not_checked']} statuses, {summ['end']['not_checked']} ends; their explorer links are in the worksheet.",
                numbers=summ, evidence="checks/6b_handcheck.json")
        elif args.which == "e":
            head = _headline_tokens("listed")         # the launchpads side by side: the newest launches of each
            pred_path = out_dir / "6e_prediction.json"
            if not pred_path.exists():
                from datetime import datetime, timezone

                target = datetime.fromisoformat(args.target).replace(tzinfo=timezone.utc).timestamp()
                pred = predict.make_prediction(head, plan.snapshot, target)
                pred_path.write_text(json.dumps(pred, indent=1, sort_keys=True) + "\n")
                parts = "; ".join(f"{k}: {v['predicted_alive']:.0f} of {v['tokens']:,} (90% interval {v['interval90_alive'][0]:.0f} to {v['interval90_alive'][1]:.0f})" for k, v in pred["launchpads"].items())
                checks.record("e", "pending", f"Committed with the first data pull: of the tokens launched in the three days before it, the number predicted to be alive at {args.target} UTC is {parts}. Scored on 15 December.",
                    numbers={"sha256": pred["sha256"], "launchpads": pred["launchpads"]}, evidence="checks/6e_prediction.json")
            else:
                pred = json.loads(pred_path.read_text())
                if plan.snapshot < pred["target"]:
                    print("the snapshot is still before the prediction's target time", file=sys.stderr)
                    return 2
                full = _headline_tokens("listed")
                alive = {r.token: (not r.ended) or (r.t0 + r.duration_days * 86400.0 > pred["target"]) for r in full.itertuples()}
                sc = predict.score(pred, alive)
                (out_dir / "6e_score.json").write_text(json.dumps(sc, indent=1, sort_keys=True) + "\n")
                lo = sum(v["interval90_alive"][0] for v in pred["launchpads"].values()); hi = sum(v["interval90_alive"][1] for v in pred["launchpads"].values())
                checks.record("e", "passed" if lo <= sc["actual_alive"] <= hi else "failed",
                    f"Predicted {sc['predicted_alive']:.0f} of {sc['tokens_scored']:,} tokens alive (90% interval {lo:.0f} to {hi:.0f}); {sc['actual_alive']} were. "
                    f"Brier score {sc['brier']:.4f}, against {sc['brier_of_always_predicting_the_actual_share']:.4f} for a forecaster who knew the final share in advance and gave it to every token.",
                    numbers=sc, evidence="checks/6e_score.json")
        elif args.which == "f":
            import subprocess

            def git(*a):
                return subprocess.run(["git", *a], capture_output=True, text=True)

            results_commit = git("log", "-1", "--format=%H", "--", "results/results.json").stdout.strip()
            if not results_commit:
                print("no committed results file yet", file=sys.stderr)
                return 2
            since = datetime.fromtimestamp(int(git("log", "-1", "--format=%ct", results_commit).stdout), timezone.utc).strftime("%Y-%m-%dT%H:%M")
            runs = json.loads(subprocess.run(
                ["gh", "run", "list", "--workflow", "rebuild.yml", "--branch", "main", "--limit", "100",
                 "--json", "databaseId,headSha,status,conclusion,createdAt,url"], capture_output=True, text=True, check=True).stdout)
            v = checks.clean_machine_verdict(runs, lambda sha: git("merge-base", "--is-ancestor", results_commit, sha).returncode == 0)
            tables = len(json.loads(Path("snapshot/tables_manifest.json").read_text()))
            terms = ("The stored API responses are not published, because CoinGecko's API terms do not allow it; the step from those responses to the token tables "
                     "is rerun by us at each daily run, and only their hashes are public.")
            if v["latest"] is None:
                checks.record("f", "pending", f"No run of the clean-machine job has finished on the results committed {since[:16].replace('T', ' ')} UTC yet. {terms}",
                              numbers={k: v[k] for k in ("completed_runs", "matched", "failed_runs")})
            else:
                lt = v["latest"]
                what = (f"every published number from them. {v['matched']} of {v['completed_runs']} finished runs matched the published file"
                        + (f"; runs {', '.join(map(str, v['failed_runs']))} did not" if v["failed_runs"] else "")
                        + f" (latest: run {lt['databaseId']}, {lt['createdAt'][:16].replace('T', ' ')} UTC). The page is published only by a run that matched.")
                checks.record("f", v["status"],
                    f"Each push since the current results were committed ({since[:16].replace('T', ' ')} UTC) started a fresh GitHub Actions machine that downloaded the {tables} frozen token tables, "
                    f"checked each against its hash in git, ran the tests and the simulated rehearsal, recomputed the survival figures from the tables in R "
                    f"(survival, cmprsk; the two implementations must agree), and rebuilt {what} {terms}",
                    numbers={"results_commit": results_commit, "tables": tables, **{k: v[k] for k in ("completed_runs", "matched", "failed_runs")}, "latest_run": lt["databaseId"]},
                    evidence=lt["url"])
        elif args.which == "g":
            diag = _diagnostics()
            readings = audit.panel_readings(RAW)
            res = audit.panel_agreement(readings, diag)
            (out_dir / "6g_panel.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
            if not res["readings_compared"]:
                curves = int(readings["pool"].nunique()) if len(readings) else 0
                last = datetime.fromtimestamp(float(_headline_tokens().t0.max()), timezone.utc).strftime("%-d %b %Y %H:%M")
                checks.record("g", "running",
                    f"Since 01:37 UTC on 10 Dec 2026 every pump.fun curve seen in the public new-pools list is re-read on-chain at 10 minutes, 1, 6, 24 and 72 hours of age: "
                    f"{curves:,} curves and {len(readings):,} readings so far. None of these curves is among the tokens analysed yet (the latest analysed launch is from {last} UTC). "
                    "Each daily rerun compares every curve in both with the balance rebuilt from CoinGecko trade rows at the same age.",
                    numbers={"curves_followed": curves, "readings": int(len(readings)), "readings_compared": 0})
                print("no curve is in both the panel and the analysed set yet")
                return 0
            checks.record("g", "passed" if res["agreement"] >= 0.95 else "failed",
                f"{res['readings_compared']:,} on-chain readings of {res['curves_compared']:,} pump.fun curves, each compared with the balance rebuilt from CoinGecko trade rows at the same age: "
                f"{res['agreement']:.1%} agree within 2% (95% interval {res['agreement_ci95'][0]:.1%} to {res['agreement_ci95'][1]:.1%}); median difference {res['median_abs_diff_sol']:.3f} SOL.",
                numbers={k: v for k, v in res.items() if k != "worst"}, evidence="checks/6g_panel.json")
    finally:
        store.close()
    print(json.dumps(checks.load().get(args.which), indent=1))
    return 0


def cmd_budget(args) -> int:
    """Credits used: our ledger beside the count the API itself reports; --sync adopts the API's count."""
    from .cg import load_env_file

    load_env_file()
    budget = _budget()
    store = _store()
    cg = _client_factory(store)()
    try:
        r = cg.get("/key", {}, kind="key", meta={"stage": "budget"})
    finally:
        store.close()
        cg.close()
    if not r.ok:
        print(f"the API did not answer: HTTP {r.status}", file=sys.stderr)
        return 1
    d = r.json()
    used, left = d.get("current_total_monthly_calls"), d.get("current_remaining_monthly_calls")
    print(f"ledger {budget.credits:.0f} credits; the API reports {used} used, {left} left of {d.get('monthly_call_credit')}")
    if args.sync and used is not None:
        budget.adopt(float(used))
        print(f"ledger set to {budget.credits:.0f}")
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

    if args.tables:
        # the frozen token tables against the hashes committed in git
        from .report import tables_manifest

        want, have = json.loads(Path(args.manifest or TABLES).read_text()), tables_manifest(args.tables)
        bad = sorted(k for k in set(want) | set(have) if want.get(k, {}).get("sha256") != have.get(k, {}).get("sha256"))
        print(f"{len(have)} table files checked, {len(bad)} problems")
        for k in bad:
            print("  " + k + (": missing" if k not in have else ": not in the manifest" if k not in want else ": hash differs"))
        return 1 if bad else 0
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
    p.add_argument("--wait-for-key", action="store_true", help="idle until the key appears in .env, then run once")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("plan", help="write the launch windows and sample sizes (after the probe, before outcomes)")
    p.add_argument("--start", default=None, help="start of the listed launch window, UTC, YYYY-MM-DD or YYYY-MM-DDTHH:MM")
    p.add_argument("--end", default=None, help="end of the listed launch window (exclusive)")
    p.add_argument("--hours", default=None, help="UTC hours of each day to list, e.g. 3,11,19; default the whole window")
    p.add_argument("--launchpads", default=None, help="CoinGecko DEX ids, comma-separated")
    p.add_argument("--per-day", default=None, help="tokens per launch day by launchpad, e.g. pump-fun=800,meteora-dbc=all")
    p.add_argument("--created-start", default=None, help="first UTC day of pump.fun launches taken from the chain")
    p.add_argument("--created-end", default=None, help="day after the last such day")
    p.add_argument("--created-per-day", type=int, default=300, help="chain launches sampled per UTC day")
    p.add_argument("--created-chunk-days", type=int, default=4, help="days per chain listing window")
    p.add_argument("--slice", default=None, help="seconds per launch-list slice by DEX where not the default, e.g. pump-fun=600")
    p.add_argument("--seed", type=int, default=20261210)
    p.add_argument("--out", default="snapshot/plan.json")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("list", help="record launch lists before they age out of the pool list (Analyst key)")
    p.add_argument("--dexes", required=True, help="comma-separated DEX ids, e.g. meteora-dbc,raydium-launchlab")
    p.add_argument("--max-age-days", type=float, default=None, help="oldest launches to list (default 6.75 days)")
    p.add_argument("--min-age-days", type=float, default=None, help="youngest launches to list (default 1 day)")
    p.add_argument("--workers", type=int, default=8)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("pull", help="fetch one round: list launches, refresh status, pull histories (Analyst key)")
    p.add_argument("--plan", default="snapshot/plan.json")
    p.add_argument("--round", default=None, help="label of this round; default today's UTC date")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--stages", default=None, help="comma-separated: lists, created, outcomes; default all three")
    p.add_argument("--rps", type=float, default=2.0, help="Solana RPC calls per second")
    p.add_argument("--full", action="store_true", help="ask for every token's trades right up to the round's data time (no cut at the reported last trade)")
    p.add_argument("--full-tokens", default=None, help="a JSON file whose \"tokens\" are pulled in full all the same (scripts/final_round_tokens.py)")
    p.add_argument("--full-unpulled", action="store_true", help="pull in full every token that has no finished pull yet")
    p.set_defaults(fn=cmd_pull)

    p = sub.add_parser("build", help="rebuild the token table and results from the raw store (no key needed)")
    p.add_argument("--plan", default="snapshot/plan.json")
    p.add_argument("--out", default="results/results.json")
    p.add_argument("--boot", type=int, default=2000)
    p.add_argument("--check", action="store_true", help="compare with the committed results instead of writing; exit 1 on any difference")
    p.add_argument("--tables", default=None, help="rebuild from these token tables only (what a clean machine has), not from the stored responses")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("check", help="run one check (a, b, e or g) and record its result")
    p.add_argument("which", choices=["a", "b", "e", "f", "g"])
    p.add_argument("--plan", default="snapshot/plan.json")
    p.add_argument("--hours", type=int, default=24, help="check a: hours drawn at random")
    p.add_argument("--sample", type=int, default=None, help="check b: tokens drawn (default 50)")
    p.add_argument("--floor-sol", type=float, default=None, help="check b: the liquidity floor in SOL at the snapshot price")
    p.add_argument("--target", default="2026-12-15T12:00:00", help="check e: the moment predicted, UTC")
    p.add_argument("--rps", type=float, default=2.0, help="Solana RPC requests per second")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("site", help="build the public page from results/ and checks/")
    p.add_argument("--out", default="site")
    p.add_argument("--repo-url", default=None)
    p.set_defaults(fn=cmd_site)

    p = sub.add_parser("readme", help="rewrite README.md's Status section from results/ and checks/")
    p.add_argument("--file", default="README.md")
    p.add_argument("--page-url", default=None)
    p.set_defaults(fn=cmd_readme)

    p = sub.add_parser("trace", help="show a token's outcome and the stored responses it came from")
    p.add_argument("token")
    p.set_defaults(fn=cmd_trace)

    p = sub.add_parser("budget", help="credits used: the ledger beside the API's own count")
    p.add_argument("--sync", action="store_true", help="set the ledger total to the API's count when that is higher")
    p.set_defaults(fn=cmd_budget)

    p = sub.add_parser("manifest", help="write the hash manifest of the raw store")
    p.add_argument("--out", default="snapshot/raw_manifest.json")
    p.set_defaults(fn=cmd_manifest)

    p = sub.add_parser("verify", help="re-hash the raw store, optionally against a manifest; or the token tables with --tables")
    p.add_argument("--manifest", default=None)
    p.add_argument("--tables", default=None, help="directory of token tables to check against snapshot/tables_manifest.json")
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
