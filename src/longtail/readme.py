"""The Status section of README.md, written from results/results.json and checks/register.json.

Every number in that section is read from those two files when the daily run
rebuilds them, so the README cannot drift from the page. The section sits
between two marker comments; nothing outside them is touched.
"""

from __future__ import annotations

import json
from pathlib import Path

from .checks import TITLES
from .figure import chain_block, display_name, headline, ordered_launchpads
from .page import LAST_ROUND, per10k

START = "<!-- status:start: written by `longtail readme` from results/results.json and checks/register.json; edits here are overwritten -->"
END = "<!-- status:end -->"


def _share(s: dict) -> str:
    if not s.get("observable"):
        return "not yet followed that long"
    if s.get("every_token_ended_before"):
        return f"none (95% bound: at most {per10k(s['ci_high'])} in 10,000)"
    return f"{per10k(s['survival'])} in 10,000 ({per10k(max(s['ci_low'], 0.0))} to {per10k(s['ci_high'])})"


def _survival_rows(block: dict, label_all: str) -> list[str]:
    head = block["cells"][block["headline_cell"]]
    rows = []
    if block["meta"].get("cohort") == "listed":
        for pad in ordered_launchpads(head):
            g = head["launchpads"][pad]
            rows.append(f"| {display_name(pad)} | {g['n']:,} | {_share(g['survival']['7'])} |")
    g = head["all"]
    rows.append(f"| **{label_all}** | {g['n']:,} | {_share(g['survival']['7'])} |")
    return rows


def _gap_rows(gap: dict) -> list[str]:
    out = []
    for name, g in [*((k, v) for k, v in gap["groups"].items() if k != "all"), ("all", gap["groups"]["all"])]:
        ratio = g["ratio"]["value"]
        out.append(
            f"| {'**All**' if name == 'all' else display_name(name)} | {g['tokens']:,} | {per10k(g['obvious']['share'])} ({per10k(g['obvious']['ci95'][0])} to {per10k(g['obvious']['ci95'][1])}) "
            f"| {per10k(g['ours']['share'])} ({per10k(g['ours']['ci95'][0])} to {per10k(g['ours']['ci95'][1])}) "
            f"| {f'{ratio:.1f}×' if ratio is not None else 'neither counts any' if g['obvious']['alive'] == 0 else 'this study counts none'} |"
        )
    return out


def status_block(results: dict, register: dict, page_url: str | None = None) -> str:
    meta = results["meta"]
    lines = [START, ""]
    when = meta["snapshot_utc"][:16].replace("T", " ")
    final = meta["snapshot_utc"][:10] >= LAST_ROUND
    lines.append(f"**Snapshot: {when} UTC.** " + (
        "This is the last round of data, and it was not a full one (METHODS.md, Amendments 11 and 12). Nothing is fetched after it."
        if final else f"One more round of data, the last, is pulled on {LAST_ROUND}; the numbers below are rebuilt from what is stored until then."))
    if page_url:
        lines.append(f"Page: <{page_url}>.")
    lines += ["", f"> {headline(results)}", ""]
    lines += ["Alive a week after launch, per 10,000 launches: at least $5,000 of real liquidity and a trade in the last 24 hours (95% interval in brackets).", "",
              "| | Launches analysed | Alive after 7 days |", "|---|---|---|"]
    lines += _survival_rows(results, "All launchpads together" if meta.get("cohort") == "listed" else "Every pump.fun launch")
    chain = chain_block(results)
    if chain is not None and chain is not results:
        c = chain["cells"][chain["headline_cell"]]["all"]
        lines.append(f"| **Every pump.fun launch, counted on Solana** | {c['n']:,} | {_share(c['survival']['7'])} |")
        if c["survival"]["30"].get("observable"):
            lines += ["", f"Every pump.fun launch, after 30 days: {_share(c['survival']['30'])}."]
    gap = results.get("obvious_recipe")
    if gap:
        a = gap["groups"]["all"]
        lines += ["", "**Against the obvious recipe.** Call a token alive today when the total pool reserve CoinGecko reports for it is at least "
                  f"${int(gap['floor_usd']):,} and it traded in the last {gap['silence_h']} hours. On the same tokens that gives "
                  f"{per10k(a['obvious']['share'])} alive in 10,000; counting only money that can be taken out of the pools gives {per10k(a['ours']['share'])}.", "",
                  "| | Tokens | Obvious recipe, per 10,000 | This study, per 10,000 | Ratio |", "|---|---|---|---|---|"]
        lines += _gap_rows(gap)
    lines += ["", "**Checks.** None is marked by the people who built this; a failed check is listed as failed.", "",
              "| | Check | State | Evidence |", "|---|---|---|---|"]
    for k in sorted(register):
        v = register[k]
        ev = v.get("evidence")
        link = "" if not ev else (f"[run]({ev})" if ev.startswith("http") else f"[`{ev}`]({ev})")
        lines.append(f"| {k} | {v.get('title') or TITLES.get(k, '')} | {v['status'].replace('_', ' ')} | {link} |")
    lines += ["", END]
    return "\n".join(lines)


def update_readme(readme="README.md", results_path="results/results.json", register_path="checks/register.json", page_url: str | None = None) -> bool:
    """Rewrite the Status section in place. Returns whether the file changed."""
    path = Path(readme)
    text = path.read_text()
    if START not in text or END not in text:
        raise ValueError(f"{readme} has no status markers")
    results = json.loads(Path(results_path).read_text())
    register = json.loads(Path(register_path).read_text())
    before, rest = text.split(START, 1)
    _, after = rest.split(END, 1)
    new = before + status_block(results, register, page_url) + after
    if new != text:
        path.write_text(new)
    return new != text
