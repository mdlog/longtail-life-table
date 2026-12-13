"""The register of checks: one entry per check, written by the tool that ran it."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

REGISTER = Path("checks/register.json")

TITLES = {
    "a": "Launches counted on-chain against CoinGecko's count",
    "b": "Tokens read from the Solana ledger and set against the tables",
    "c": "Headline recomputed from Dune's decoded Solana tables",
    "d": "A planted survival rate recovered from simulated data",
    "e": "A prediction committed in advance, scored on 15 December",
    "f": "Every number rebuilt from the frozen snapshot on a clean machine",
    "g": "Bonding curves re-read on-chain at fixed ages",
}
STATUSES = ("passed", "failed", "running", "pending", "not_run")


def load(path: str | Path = REGISTER) -> dict:
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}


def record(check: str, status: str, result: str, *, numbers: dict | None = None, evidence: str | None = None, path: str | Path = REGISTER) -> dict:
    """Set one check's entry. `result` is one or two plain sentences with the numbers in them."""
    if check not in TITLES or status not in STATUSES:
        raise ValueError(f"unknown check or status: {check} {status}")
    reg = load(path)
    reg[check] = {
        "title": TITLES[check],
        "status": status,
        "result": result,
        "numbers": numbers or {},
        "evidence": evidence,
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(reg.items())), indent=1, sort_keys=True) + "\n")
    return reg[check]


def clean_machine_verdict(runs: list[dict], covers_results) -> dict:
    """Check f from the clean-machine job's runs.

    `runs` are GitHub Actions runs of the rebuild job on main (databaseId, headSha, status, conclusion,
    createdAt, url). `covers_results(sha)` says whether that commit contains the current results file.
    A cancelled run was superseded by a newer push and counts for nothing. Any run on the current
    results that failed fails the check: a rebuild that differed once is not cured by a later one.
    """
    done = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") in ("success", "failure") and covers_results(r["headSha"])]
    done.sort(key=lambda r: r["createdAt"])
    failed = [r for r in done if r["conclusion"] == "failure"]
    status = "failed" if failed else ("passed" if done else "pending")
    return {
        "status": status,
        "completed_runs": len(done),
        "matched": len(done) - len(failed),
        "failed_runs": [r["databaseId"] for r in failed],
        "latest": done[-1] if done else None,
    }
