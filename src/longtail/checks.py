"""The register of checks: one entry per check, written by the tool that ran it."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

REGISTER = Path("checks/register.json")

TITLES = {
    "a": "Launches counted on-chain against CoinGecko's count",
    "b": "50 random tokens verified by transaction signature",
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
