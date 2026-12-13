"""Which tokens the final round pulls right up to its data time (METHODS.md, Amendment 11).

The final round cannot afford to pull every token to its data time. It pulls in full
  1. the tokens Amendment 6 always pulls in full (they have left their launch pool),
  2. the control tokens (one in twenty),
  3. the tokens that have no finished pull yet,
  4. every token that held $1,000 of real liquidity at any moment in the rows stored
     before the final round, and every token those rows cannot decide.
Rules 1 to 3 are applied by the pull itself. This script makes the list for rule 4
from the stored responses alone. It makes no API call.

    uv run python scripts/final_round_tokens.py --out snapshot/final_round_tokens.json
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from longtail import pipeline  # noqa: E402
from longtail.adapters import load_quote_assets  # noqa: E402

FLOOR_USD = 1_000.0


def last_round(progress_path: Path) -> tuple[str, float]:
    """Tag and data time of the newest dated round in the progress file."""
    best = None
    for line in progress_path.read_text().splitlines():
        if '"round|' not in line:
            continue
        mark = json.loads(line)
        tag = mark["task"].split("|", 1)[1]
        if len(tag) == 10 and (best is None or mark["t_to"] > best[1]):
            best = (tag, mark["t_to"])
    if best is None:
        raise SystemExit("no dated round in the progress file")
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default="data/raw")
    ap.add_argument("--plan", default="snapshot/plan.json")
    ap.add_argument("--quotes", default="config/quote_assets.json")
    ap.add_argument("--progress", default="data/work/progress.jsonl")
    ap.add_argument("--work", required=True, help="an empty scratch folder; not the daily run's work folder")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    tag, t_to = last_round(Path(a.progress))
    plan = replace(pipeline.Plan.load(a.plan), snapshot=t_to, raw_until=None)
    quotes = load_quote_assets(a.quotes)
    status = pipeline.parse_status(a.raw)
    pulled = set()
    for line in Path(a.progress).read_text().splitlines():
        if '"history_latest|' in line:
            pulled.add(json.loads(line)["task"].split("|")[1])

    listed, counts = set(), {}
    for cohort in ("listed", "created"):
        tokens, diag = pipeline.build(a.raw, plan, quotes, Path(a.work) / cohort, cohort=cohort)
        if cohort == "listed":
            sample = set(pipeline.draw_sample(pipeline.parse_cohort(a.raw, plan), plan.per_stratum, plan.seed)["token"])
        else:
            sample = set(pipeline.parse_created(a.raw, plan)[0]["token"])
        analysed = set(diag["tokens"]["token"])
        at_floor = tokens[tokens["floor_usd"] == FLOOR_USD]
        reached = set(at_floor.loc[at_floor["cause"] != "never_reached_floor", "token"])
        undecided = {t for t in sample - analysed if t in status}
        never_pulled = {t for t in sample if t not in pulled}
        left_pool = {t for t in sample if pipeline.needs_full_history(status.get(t))}
        control = {t for t in sample if pipeline.is_control(t)}
        rule4 = reached | undecided
        full = rule4 | never_pulled | left_pool | control
        counts[cohort] = {
            "sampled": len(sample), "analysed": len(analysed), "excluded": diag["excluded"],
            "reached_floor": len(reached), "undecided_by_stored_rows": len(undecided),
            "rule_1_left_launch_pool": len(left_pool), "rule_2_control": len(control), "rule_3_no_finished_pull": len(never_pulled),
            "rule_4_added_to_rules_1_to_3": len(rule4 - never_pulled - left_pool - control),
            "pulled_in_full": len(full), "cut_at_reported_last_trade": len(sample - full),
        }
        listed |= rule4
    out = {
        "made_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rule": "METHODS.md, Amendment 11, rule 4",
        "floor_usd": FLOOR_USD,
        "rows_stored_up_to_round": tag,
        "judged_at": pipeline._iso(t_to),
        "counts": counts,
        "tokens": sorted(listed),
    }
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "tokens"}, indent=1))
    print(f"{len(listed)} tokens -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
