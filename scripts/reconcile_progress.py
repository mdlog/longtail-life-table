"""Compare the list of finished pulls of one round with what the raw store actually holds.

Written after the power cut of 12 December 2026 (METHODS, amendment 11). Until that day a
token was marked as pulled as soon as the API had answered, while the answers were still in
memory. This script reads every mark of the round and checks that the store bears it out:

  trades     the number of trade rows the mark records is the number stored for the token in
             the round, and the requests stored with all their pages and a last page that ended
             them reach from where the pull started to where the mark says it got (a request the
             server gave up on part way is asked again in smaller spans; its pages stay in the
             store and count as rows, not as reach);
  liquidity  every pool with liquidity events has its pages stored, ending on a last page;
  balances   every pool the token's status did not report was asked for by address.

A mark that fails on trades would make the next round start after trades that were never
stored. With --apply such a mark is taken back: a line is appended to the progress file that
restores where the token's history stood before the round (the file itself is copied first).
Liquidity events and balances are asked for again in full at every round, so a mark that fails
only there needs no change; it is reported.

    python scripts/reconcile_progress.py 2026-12-12 [--apply]
"""

from __future__ import annotations

import argparse
import collections
import json
import shutil
import sys
import time
from pathlib import Path

import pyarrow.parquet as pq

from longtail.adapters import LP_EVENT_DEXES
from longtail.pipeline import parse_status

RAW, WORK = Path("data/raw"), Path("data/work")


def read_marks(round_tag: str):
    latest: dict[str, dict] = {}
    before: dict[str, dict | None] = {}
    marks: dict[str, dict] = {}
    started = None
    for line in open(WORK / "progress.jsonl"):
        d = json.loads(line)
        task = d["task"]
        if task == f"round|{round_tag}":
            started = d["t_to"]
        elif task.startswith("history_latest|"):
            latest[task.split("|")[1]] = d
        elif task.startswith("history|") and task.endswith(f"|{round_tag}"):
            tok = task.split("|")[1]
            before[tok] = latest.get(tok)
            marks[tok] = d
    return started, marks, before, latest


def stored(day: str, round_tag: str):
    """What the store holds of the round: trade rows and windows, liquidity pages, pools asked for."""
    rows = collections.Counter()
    windows: dict[str, dict] = collections.defaultdict(dict)        # token -> (from, to) -> {page: ended}
    lp: dict[tuple, dict] = collections.defaultdict(dict)           # (token, pool) -> {page: ended}
    asked: dict[str, set] = collections.defaultdict(set)
    base = RAW / "source=coingecko-pro"
    for part in sorted((base / "kind=token_trades_range" / f"dt={day}").glob("part-*.parquet")):
        t = pq.read_table(part, columns=["status", "meta", "body"])
        for status, meta, body in zip(*(t.column(c).to_pylist() for c in t.column_names)):
            if status != 200:
                continue
            m, d = json.loads(meta), json.loads(body)
            rows[m["token"]] += len(d.get("data", []))
            windows[m["token"]].setdefault((m["from"], m["to"]), {})[m["page"]] = not (d.get("meta") or {}).get("next_cursor")
    for part in sorted((base / "kind=liquidity_events" / f"dt={day}").glob("part-*.parquet")):
        t = pq.read_table(part, columns=["status", "meta", "body"])
        for status, meta, body in zip(*(t.column(c).to_pylist() for c in t.column_names)):
            if status != 200:
                continue
            m, d = json.loads(meta), json.loads(body)
            lp[(m["token"], m["pool"])][m["page"]] = not (d.get("meta") or {}).get("next_cursor")
    for part in sorted((base / "kind=pools_multi" / f"dt={day}").glob("part-*.parquet")):
        t = pq.read_table(part, columns=["status", "meta"])
        for status, meta in zip(t.column("status").to_pylist(), t.column("meta").to_pylist()):
            m = json.loads(meta)
            if status == 200 and m.get("tag") == round_tag and m.get("token"):
                asked[m["token"]].update(m.get("pools", []))
    return rows, windows, lp, asked


def whole(pages: dict) -> bool:
    """Pages 1..n all there, and the last one ended the listing."""
    return bool(pages) and sorted(pages) == list(range(1, len(pages) + 1)) and pages[len(pages)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("round")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out", default=None, help="where to write the list of marks that failed")
    args = ap.parse_args()
    started, marks, before, latest = read_marks(args.round)
    if started is None:
        print(f"no round {args.round} in the progress file", file=sys.stderr)
        return 2
    rows, windows, lp, asked = stored(args.round, args.round)
    status = parse_status(RAW)
    bad_trades, bad_lp, bad_pools, unfinished = {}, {}, {}, 0
    for tok, mark in marks.items():
        if not mark.get("complete"):
            unfinished += 1                      # its history was not moved on: the next round asks from the old place
            continue
        now, was = latest.get(tok) or {}, before.get(tok) or {}
        why = []
        if rows[tok] != mark["rows"]:
            why.append(f"{mark['rows']} trade rows marked, {rows[tok]} stored")
        w = {span: pages for span, pages in windows.get(tok, {}).items() if whole(pages)}
        if now.get("to") is not None and (was.get("to") is None or now["to"] > was["to"]):
            reach = None if was.get("to") is None else int(was["to"])
            for lo, hi in sorted(w):
                if reach is None:
                    reach = hi
                elif lo <= reach:
                    reach = max(reach, hi)
            if not w or reach is None or reach < int(now["to"]) or (was.get("to") is not None and min(lo for lo, _ in w) > int(was["to"])):
                why.append(f"trade windows stop at {reach}, the mark says {int(now['to'])}")
        if why:
            bad_trades[tok] = why
        pools = now.get("pools", {})
        short = [p for p, dex in pools.items() if dex in LP_EVENT_DEXES and not whole(lp.get((tok, p), {}))]
        if short:
            bad_lp[tok] = short
        known = (status.get(tok) or {}).get("pools") or {}
        unasked = [p for p in pools if p not in known and p not in asked.get(tok, set())]
        if unasked:
            bad_pools[tok] = unasked
    print(f"round {args.round}: {len(marks)} tokens marked as pulled, {unfinished} of them marked incomplete (asked again next round as they are)")
    print(f"  trades not borne out by the store:        {len(bad_trades)}")
    print(f"  liquidity events not borne out:           {len(bad_lp)}  (asked again in full next round)")
    print(f"  pool balances not borne out:              {len(bad_pools)}  (asked again next round)")
    report = {"round": args.round, "marked": len(marks), "marked_incomplete": unfinished,
              "trades": bad_trades, "liquidity": bad_lp, "balances": bad_pools}
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    if args.apply and bad_trades:
        backup = WORK / f"progress.before-reconcile-{args.round}.jsonl"
        if not backup.exists():
            shutil.copy2(WORK / "progress.jsonl", backup)
        with open(WORK / "progress.jsonl", "a") as f:
            for tok in sorted(bad_trades):
                was = before.get(tok) or {}
                line = {"task": f"history_latest|{tok}", "pools": was.get("pools", {}), "taken_back": args.round, "taken_back_at": time.time()}
                if was.get("to") is not None:
                    line["to"] = was["to"]
                f.write(json.dumps(line, sort_keys=True) + "\n")
        print(f"  {len(bad_trades)} marks taken back; the file as it was: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
