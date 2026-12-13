"""Set the survival figures recomputed in R beside the ones this project publishes.

R (survival, cmprsk) reads the frozen token tables itself (scripts/r_crosscheck.R).
This script runs it, recomputes the same quantities with the project's own
estimators from the same tables, and compares, group by group and age by age:

  survival      Kaplan-Meier and its 95% log-log interval   lifelines, with  against  survival::survfit (robust = FALSE)
                                                            Greenwood on the weighted counts
  incidence     cumulative incidence by cause, weighted      closed form      against  survival::survfit (multi-state)
  unweighted    cumulative incidence by cause, no weights    closed form      against  cmprsk::cuminc

and, where results/results.json publishes a figure R also computed, that figure too.

    uv run python scripts/r_crosscheck.py --tables data/work/tables --out checks/6f_r_crosscheck.json
        [--docker longtail-r:4.4.2]     run R from a container image when Rscript is not installed
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from longtail import analysis  # noqa: E402
from longtail import survival as sv  # noqa: E402

TOL_POINT = 1e-9         # two implementations of the same product formula
TOL_INTERVAL = 1e-6      # the interval goes through logs of numbers near zero
TOL_PUBLISHED = 1e-6     # published figures are rounded to six decimals


def run_r(tables: Path, out: Path, docker: str | None) -> None:
    script = Path(__file__).with_name("r_crosscheck.R").resolve()
    if shutil.which("Rscript"):
        cmd = ["Rscript", str(script), str(tables), str(out)]
    elif docker:
        cmd = ["docker", "run", "--rm", "--network", "none", "-v", f"{script.parent}:/scripts:ro", "-v", f"{tables.resolve()}:/tables:ro",
               "-v", f"{out.parent.resolve()}:/out", docker, "Rscript", "/scripts/r_crosscheck.R", "/tables", f"/out/{out.name}"]
    else:
        raise SystemExit("Rscript is not installed; pass --docker <image> to run it from a container")
    subprocess.run(cmd, check=True)


def step(series: pd.Series, t: float) -> float:
    return sv._step_at(series, t)


def compare_group(g: pd.DataFrame, r: dict, worst: dict, rows: list, name: str) -> None:
    d, e, w = g["duration_days"].to_numpy(float), g["ended"].to_numpy(bool), g["weight"].to_numpy(float)
    weights = None if np.allclose(w, w[0]) else sv.effective_weights(w)
    causes = [c if en else None for c, en in zip(g["cause"], e)]
    assert r["n"] == len(g) and r["ended"] == int(e.sum()), f"{name}: R read {r['n']} tokens, {r['ended']} ended; the table has {len(g)}, {int(e.sum())}"

    def note(kind: str, age: float, ours: float, theirs, tol: float) -> None:
        if theirs is None or (isinstance(ours, float) and np.isnan(ours)):
            if not (theirs is None and np.isnan(ours)):
                worst.setdefault("one_side_missing", []).append(f"{name} {kind} at {age}")
            return
        diff = abs(ours - float(theirs))
        k = worst.setdefault(kind, {"compared": 0, "largest_difference": 0.0, "tolerance": tol, "where": None})
        k["compared"] += 1
        if diff > k["largest_difference"]:
            k["largest_difference"], k["where"] = diff, f"{name}, age {age:g} days"

    kmf = sv.km_fit(d, e, weights)
    sf, ci = kmf.survival_function_.iloc[:, 0], sv.km_interval(kmf)
    for p in r["km"]:
        a = p["age"]
        note("survival", a, step(sf, a), p["survival"], TOL_POINT)
        if 0.0 < p["survival"] < 1.0:
            note("interval", a, step(ci.iloc[:, 0], a), p["ci_low"], TOL_INTERVAL)
            note("interval", a, step(ci.iloc[:, 1], a), p["ci_high"], TOL_INTERVAL)
        rows.append({"group": name, "age_days": a, "survival_python": step(sf, a), "survival_r": p["survival"], "interval_python": [step(ci.iloc[:, 0], a), step(ci.iloc[:, 1], a)], "interval_r": [p["ci_low"], p["ci_high"]]})
    # R's robust interval for weighted groups: not expected to equal the published one. How far apart they are is reported.
    for p, q in zip(r["km"], r.get("km_robust", [])):
        rows[len(rows) - len(r["km"]) + r["km"].index(p)]["interval_r_robust"] = [q["ci_low"], q["ci_high"]]
        if 0.0 < p["survival"] < 1.0 and q["ci_low"] is not None:
            k = worst.setdefault("robust_interval_beside_published", {"compared": 0, "largest_difference": 0.0, "tolerance": None, "where": None, "robust_is_narrower": 0, "robust_is_wider": 0})
            k["compared"] += 1
            wide_pub, wide_rob = p["ci_high"] - p["ci_low"], q["ci_high"] - q["ci_low"]
            k["robust_is_narrower" if wide_rob < wide_pub else "robust_is_wider"] += 1
            diff = max(abs(p["ci_low"] - q["ci_low"]), abs(p["ci_high"] - q["ci_high"]))
            if diff > k["largest_difference"]:
                k["largest_difference"], k["where"] = diff, f"{name}, age {p['age']:g} days"
    ages = [p["age"] for p in r.get("incidence", [])]
    if ages:
        ours = sv.cumulative_incidence_exact(d, causes, ages, weights)
        plain = sv.cumulative_incidence_exact(d, causes, ages, None)
        for p, q in zip(r["incidence"], r["incidence_unweighted"]):
            for cause in ours:
                note("incidence", p["age"], ours[cause][p["age"]], p.get(cause), TOL_POINT)
                note("unweighted", q["age"], plain[cause][q["age"]], q.get(cause), TOL_POINT)


def compare_published(block: dict, r: dict, worst: dict, name: str) -> None:
    """Figures in results.json that R computed too: survival and incidence at 7 and 30 days where the group was followed that long."""
    by_age = {p["age"]: p for p in r["km"]}
    inc = {p["age"]: p for p in r.get("incidence", [])}
    for h in (7.0, 30.0):
        s = block["survival"][str(int(h))]
        if not s.get("observable") or s.get("every_token_ended_before") or h not in by_age:
            continue
        k = worst.setdefault("published", {"compared": 0, "largest_difference": 0.0, "tolerance": TOL_PUBLISHED, "where": None})
        pairs = [(s["survival"], by_age[h]["survival"])]
        if 0.0 < by_age[h]["survival"] < 1.0:
            pairs += [(s["ci_low"], by_age[h]["ci_low"]), (s["ci_high"], by_age[h]["ci_high"])]
        pairs += [(v[str(int(h))], inc[h].get(c, 0.0)) for c, v in block["incidence_exact"].items() if h in inc and v[str(int(h))] is not None]
        for ours, theirs in pairs:
            k["compared"] += 1
            diff = abs(ours - theirs)
            if diff > k["largest_difference"]:
                k["largest_difference"], k["where"] = diff, f"{name}, {int(h)} days"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tables", required=True)
    ap.add_argument("--results", default="results/results.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--docker", default=None)
    ap.add_argument("--r-json", default=None, help="use an R output already made (skips running R)")
    a = ap.parse_args()
    tables = Path(a.tables)
    with tempfile.TemporaryDirectory() as tmp:
        rj = Path(a.r_json) if a.r_json else Path(tmp) / "r.json"
        if not a.r_json:
            run_r(tables, rj, a.docker)
        r = json.loads(rj.read_text())
    results = json.loads(Path(a.results).read_text()) if Path(a.results).exists() else None
    f, w, anom = analysis.HEADLINE
    worst: dict = {}
    rows: list = []
    cohorts = {}
    for cohort in ("listed", "created"):
        path = tables / f"{cohort}_tokens.parquet"
        if not path.exists() or cohort not in r:
            continue
        t = pd.read_parquet(path)
        h = t[(t["floor_usd"] == f) & (t["silence_h"] == w) & (t["anomalous_included"] == anom)]
        groups, _ = analysis.assign_groups(h["launchpad"])
        h = h.assign(group=groups.values)
        assert r[cohort]["tokens"] == len(h), f"{cohort}: R read {r[cohort]['tokens']} tokens, the table has {len(h)}"
        published = None
        if results is not None:
            top = results if cohort == "listed" else results.get("pump_fun_all_launches")
            published = top["cells"][top["headline_cell"]] if top else None
        for name, rg in r[cohort]["groups"].items():
            g = h if name == "all" else h[h["group"] == name]
            compare_group(g, rg, worst, rows, f"{cohort}/{name}")
            if published is not None:
                block = published["all"] if name == "all" else published["launchpads"].get(name)
                if block:
                    compare_published(block, rg, worst, f"{cohort}/{name}")
        cohorts[cohort] = {"tokens": int(len(h)), "groups": sorted(r[cohort]["groups"])}
    failed = [k for k, v in worst.items() if k == "one_side_missing" or (v["tolerance"] is not None and v["largest_difference"] > v["tolerance"])]
    out = {
        "made_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "r": r["r"], "r_packages": r["packages"],
        "python_packages": {"lifelines": __import__("lifelines").__version__},
        "definition": r["definition"],
        "snapshot_utc": (results or {}).get("meta", {}).get("snapshot_utc"),
        "cohorts": cohorts,
        "comparisons": worst,
        "agree": not failed,
        "survival_by_group_and_age": [{k: (round(v, 12) if isinstance(v, float) else v) for k, v in row.items()} for row in rows],
    }
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    for kind, v in worst.items():
        if kind == "one_side_missing":
            print(f"  one side missing: {v}")
        else:
            tol = "reported, not a test" if v["tolerance"] is None else f"tolerance {v['tolerance']:g}"
            print(f"  {kind:11s} {v['compared']:5d} comparisons, largest difference {v['largest_difference']:.3g} ({tol}) at {v['where']}")
    print("R and Python agree" if not failed else f"R AND PYTHON DISAGREE on: {', '.join(failed)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
