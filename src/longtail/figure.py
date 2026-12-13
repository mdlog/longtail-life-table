"""The headline figure, drawn as SVG straight from the results file.

One figure, two aligned panels sharing the launchpad rows:

* left  - share of tokens still alive 7 and 30 days after launch, as a dot
          with its 95% interval, on one scale;
* right - what happened to every launch by the horizon: still alive, or ended
          by each cause, as one bar per launchpad on a 0-100% scale.

The figure carries everything a lone screenshot needs: the finding in the
title, the definition, n, the launch dates and the data credit.

Colours: the four hues are slots 1-4 of a palette checked for colour-blind
separation (adjacent pairs, light and dark); the two greys are context. Text
never takes a series colour. The standalone file uses the light values; inside
the page the same marks follow the page's light or dark variables.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

from .lifecycle import NEVER, PULLED, SILENT, SOLD, UNOBSERVED

W = 1200
FONT = "Archivo, 'Helvetica Neue', Arial, system-ui, sans-serif"

NAMES = {
    "pump-fun": "pump.fun",
    "pumpswap": "PumpSwap",
    "meteora-dbc": "Meteora DBC",
    "raydium-launchlab": "Raydium LaunchLab",
    "stonkfun": "Stonk.fun",
    "moonshot": "Moonshot",
    "boop-fun": "Boop",
    "heaven": "Heaven",
    "bags-fm": "Bags",
    "letsbonk-fun": "Letsbonk",
    "moonit": "Moonit",
    "other": "Other launchpads",
}

# Segment order in the bar, with (css class, light fill, label ink, legend name).
SEGMENTS = (
    ("alive", "lt-alive", "#257de0", "#ffffff", "Still alive"),
    (PULLED, "lt-pulled", "#f47230", "#ffffff", "Liquidity pulled"),
    (SOLD, "lt-sold", "#00b894", "#ffffff", "Sold down"),
    (SILENT, "lt-silent", "#f2a600", "#0b0b0b", "Trading stopped"),
    (UNOBSERVED, "lt-unseen", "#8a8f8c", "#ffffff", "Liquidity gone, cause not seen"),
    (NEVER, "lt-never", "#cdd2cf", "#0b0b0b", "Never reached the floor"),
)

CSS = """
.lt-bg{fill:var(--lt-surface,#ffffff)}
.lt-ink{fill:var(--lt-ink,#14201a)}
.lt-ink2{fill:var(--lt-ink2,#55635b)}
.lt-grid{stroke:var(--lt-grid,#e4e8e5);stroke-width:1}
.lt-axis{stroke:var(--lt-axis,#bcc4bf);stroke-width:1}
.lt-rule{stroke:var(--lt-grid,#e4e8e5);stroke-width:1}
.lt-alive{fill:var(--lt-alive,#257de0)}
.lt-alive30{fill:var(--lt-alive30,#0f4a96)}
.lt-band{fill:var(--lt-band,#b6d5f8)}
.lt-pulled{fill:var(--lt-pulled,#f47230)}
.lt-sold{fill:var(--lt-sold,#00b894)}
.lt-silent{fill:var(--lt-silent,#f2a600)}
.lt-unseen{fill:var(--lt-unseen,#8a8f8c)}
.lt-never{fill:var(--lt-never,#cdd2cf)}
.lt-ring{stroke:var(--lt-surface,#ffffff);stroke-width:2}
.lt-warn{fill:#b3261e}
.lt-on-dark{fill:#ffffff}
.lt-on-light{fill:#0b0b0b}
text{font-family:%s}
""" % FONT


def display_name(dex_id: str) -> str:
    return NAMES.get(dex_id, dex_id.replace("-", " ").title())


def pct(x: float, digits: int | None = None) -> str:
    """A share as a percentage: one decimal, two below 1%, none from 99.95% up to stay honest about rounding."""
    v = x * 100
    if digits is None:
        digits = 2 if v < 1 else 1
    return f"{v:.{digits}f}%"


def alive_text(s: dict, short: bool = False) -> str:
    """A survival share as words: a curve that reached zero reads as none, with its exact upper bound (METHODS amendment 10)."""
    if s.get("every_token_ended_before"):
        return f"0 (at most {pct(s['ci_high'])})" if short else f"none (95% bound: at most {pct(s['ci_high'])})"
    return pct(s["survival"])


def _nice_max(x: float) -> tuple[float, float]:
    """Axis maximum and tick step for a share scale that must reach x."""
    for top, step in ((0.01, 0.0025), (0.02, 0.005), (0.05, 0.01), (0.10, 0.02), (0.20, 0.05), (0.30, 0.10), (0.50, 0.10), (1.0, 0.25)):
        if x <= top:
            return top, step
    return 1.0, 0.25


def _wrap(text: str, max_chars: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > max_chars:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    return lines + ([cur] if cur else [])


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%-d %b %Y")


def _span(lo: float, hi: float) -> str:
    """A date range in as few words as it takes: 3 to 13 Dec 2026, 1 Nov to 13 Dec 2026."""
    a, b = datetime.fromtimestamp(lo, timezone.utc), datetime.fromtimestamp(hi, timezone.utc)
    if (a.year, a.month, a.day) == (b.year, b.month, b.day):
        return _date(hi)
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day} to {_date(hi)}"
    if a.year == b.year:
        return f"{a.strftime('%-d %b')} to {_date(hi)}"
    return f"{_date(lo)} to {_date(hi)}"


def ordered_launchpads(head: dict) -> list[str]:
    """Named launchpads by 7-day survival, highest first; the pooled rest last."""
    def key(name):
        s = head["launchpads"][name]["survival"]["7"]
        return (name == "other", -(s.get("survival") or -1.0), name)

    return sorted(head["launchpads"], key=key)


def chain_block(results: dict) -> dict | None:
    """The pump.fun cohort taken from the chain, wherever it sits in the results."""
    if results["meta"].get("cohort") == "created":
        return results
    return results.get("pump_fun_all_launches")


def headline(results: dict) -> str:
    """The finding, as a plain reading of the numbers and of the rule fixed in advance."""
    head = results["cells"][results["headline_cell"]]
    floor = int(head["settings"]["floor_usd"])
    listed = results["meta"].get("cohort") == "listed"            # launches the pool list carried: they had traded
    who = "tokens that traded" if listed else "tokens"
    chain = chain_block(results)
    tail = ""
    if chain is not None:
        c = chain["cells"][chain["headline_cell"]]["all"]["survival"]
        if c["30"].get("observable") and c["30"].get("every_token_ended_before"):
            tail = f" Of every pump.fun launch, none sampled still had real liquidity after 30 days (at most {pct(c['30']['ci_high'])})."
        elif c["30"].get("observable"):
            tail = f" Of every pump.fun launch, {pct(c['30']['survival'])} still do after 30 days."
        elif c["7"].get("observable") and chain is not results:
            tail = f" Counting every pump.fun launch, traded or not: {alive_text(c['7'])}."
    if chain is results:
        c = head["all"]["survival"]
        if not c["7"].get("observable"):
            return "No pump.fun launch has been followed for 7 days yet"
        if c["30"].get("observable"):
            return f"A week after launch, {pct(c['7']['survival'])} of pump.fun tokens still have real liquidity. After 30 days, {pct(c['30']['survival'])}."
        return f"A week after launch, {pct(c['7']['survival'])} of pump.fun tokens still have real liquidity."
    named = [n for n in ordered_launchpads(head) if n != "other" and head["launchpads"][n]["survival"]["7"].get("observable")]
    if not named:
        return "No launchpad has been followed for 7 days yet." + tail
    s = {n: head["launchpads"][n]["survival"]["7"]["survival"] for n in named}
    if not tail:
        never = head["all"]["incidence_exact"][NEVER]["7"] or 0.0
        tail = f" {pct(never, 0)} of all launches never reached ${floor:,} of real liquidity." if never >= 0.5 else ""
    if len(named) == 1:
        return f"A week after launch, {pct(s[named[0]])} of {display_name(named[0])} {who} still have real liquidity.{tail}"
    best, worst = named[0], named[-1]
    separated = {frozenset(pair) for pair in results["conclusion"].get("separated_pairs", [])}
    if frozenset((best, worst)) in separated:
        return (
            f"A week after launch, {pct(s[best])} of {display_name(best)} {who} still have real liquidity, "
            f"against {pct(s[worst])} on {display_name(worst)}.{tail}"
        )
    return (
        f"A week after launch, {pct(s[worst])} to {pct(s[best])} of {who} still have real liquidity, "
        f"and the data does not separate the launchpads.{tail}"
    )


def _t(x, y, text, cls="lt-ink", size=14, weight=400, anchor="start", extra="") -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{cls}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}"{extra}>{html.escape(text)}</text>'


def _blocks(results: dict) -> list[dict]:
    """What the figure shows, top to bottom: the launchpads side by side, then every pump.fun launch."""
    out = []
    chain = chain_block(results)
    for r in ([results] if chain is None or chain is results else [results, chain]):
        head, meta = r["cells"][r["headline_cell"]], r["meta"]
        pads = ordered_launchpads(head)
        seen = lambda h: any(head["launchpads"][p]["survival"][h].get("observable") for p in pads)  # noqa: E731
        horizons = tuple(h for h in ("7", "30") if seen(h)) or ("7",)
        span = _span(*meta["launch_window_utc"])
        note = None
        if meta.get("cohort") == "created":
            launches = ((r.get("audit") or {}).get("chain_listing") or {}).get("launches")
            sampled = f" sampled from {launches:,}" if launches else ""
            title = f"Every pump.fun launch, counted on Solana, {span} (n = {meta['tokens']:,}{sampled})"
            names = {"pump-fun": "pump.fun, all launches"}
        elif meta.get("cohort") == "listed":
            title = f"Launches that had traded at least once, {span} (n = {meta['tokens']:,})"
            names = {}
            if "30" not in horizons:
                note = "30 days cannot be answered for these: CoinGecko's pool list drops a pool about a week after its last trade, so older launches cannot be listed."
        else:
            title = f"Tokens launched {span} (n = {meta['tokens']:,})"
            names = {}
        out.append({"head": head, "pads": pads, "horizons": horizons, "bar": horizons[-1], "title": title, "names": names, "note": note})
    return out


def build_svg(results: dict) -> str:
    head = results["cells"][results["headline_cell"]]
    meta, settings = results["meta"], head["settings"]
    simulated = bool(meta.get("simulated"))
    blocks = _blocks(results)

    left, right = 56, W - 56
    ax0, ax1 = 336, 640           # left panel scale
    bx0, bx1 = 716, right         # right panel scale
    out: list[str] = []

    y = 0
    if simulated:
        out.append(f'<rect x="0" y="0" width="{W}" height="40" class="lt-warn"/>')
        out.append(_t(left, 26, "Simulated data. A layout rehearsal with planted outcomes, not a result.", "lt-on-dark", 16, 700))
        y = 40
    y += 62
    for line in _wrap(headline(results), 66):
        out.append(_t(left, y, line, "lt-ink", 29, 700))
        y += 37
    sub = (
        f"Solana launchpad tokens. A token is alive while it holds at least ${int(settings['floor_usd']):,} of real liquidity "
        f"(SOL, stablecoins or other outside assets actually in its pools) and has traded in the last {settings['silence_h']} hours. "
        "Kaplan-Meier estimates with 95% intervals."
    )
    for line in _wrap(sub, 128):
        out.append(_t(left, y, line, "lt-ink2", 15.5))
        y += 22
    y += 20

    # the legend of the right panel, once
    lx = left
    for _, cls, _, _, label in SEGMENTS:
        if label == "Never reached the floor":
            label = f"Never reached ${int(settings['floor_usd']):,}"
        out.append(f'<rect x="{lx}" y="{y - 10}" width="11" height="11" rx="2" class="{cls}"/>')
        out.append(_t(lx + 17, y, label, "lt-ink2", 12.5))
        lx += 17 + len(label) * 6.6 + 22
    y += 30

    # one scale for every block, so the same launchpad can be compared across them
    reach = max(
        [b["head"]["launchpads"][p]["survival"][h].get("ci_high", 0.0) for b in blocks for p in b["pads"] for h in b["horizons"] if b["head"]["launchpads"][p]["survival"][h].get("observable")] or [0.01]
    )
    amax, astep = _nice_max(reach * 1.25)
    ax = lambda v: ax0 + (ax1 - ax0) * min(v, amax) / amax  # noqa: E731
    bxs = lambda v: bx0 + (bx1 - bx0) * v                    # noqa: E731

    for bi, b in enumerate(blocks):
        bhead, pads, horizons = b["head"], b["pads"], b["horizons"]
        two = len(horizons) == 2
        row_h = 78 if two else 58
        out.append(f'<line x1="{left}" y1="{y - 6}" x2="{right}" y2="{y - 6}" class="lt-axis"/>')
        y += 18
        out.append(_t(left, y, b["title"], "lt-ink", 15.5, 700))
        y += 26
        out.append(_t(left, y, "Launchpad", "lt-ink2", 13, 600))
        out.append(_t(ax0, y, "Still alive after 7 and 30 days" if two else f"Still alive after {horizons[0]} days", "lt-ink2", 13, 600))
        out.append(_t(bx0, y, f"What became of them by day {b['bar']}", "lt-ink2", 13, 600))
        y += 12
        top = y
        bottom = top + row_h * len(pads)
        k = 0
        while k * astep <= amax + 1e-9:
            v = k * astep
            out.append(f'<line x1="{ax(v):.1f}" y1="{top}" x2="{ax(v):.1f}" y2="{bottom}" class="{"lt-axis" if k == 0 else "lt-grid"}"/>')
            out.append(_t(ax(v), bottom + 20, "0" if k == 0 else pct(v, 0 if astep >= 0.01 else 1 if astep >= 0.005 else 2), "lt-ink2", 12, anchor="middle"))
            k += 1
        for v in (0, 0.25, 0.5, 0.75, 1.0):
            out.append(f'<line x1="{bxs(v):.1f}" y1="{top}" x2="{bxs(v):.1f}" y2="{bottom}" class="{"lt-axis" if v == 0 else "lt-grid"}"/>')
            out.append(_t(bxs(v), bottom + 20, "0" if v == 0 else f"{int(v * 100)}%", "lt-ink2", 12, anchor="middle" if v < 1 else "end"))

        for i, pad in enumerate(pads):
            g = bhead["launchpads"][pad]
            name = b["names"].get(pad, display_name(pad))
            yc = top + row_h * i + row_h / 2
            if i:
                out.append(f'<line x1="{left}" y1="{top + row_h * i}" x2="{right}" y2="{top + row_h * i}" class="lt-rule"/>')
            out.append(_t(left, yc - 3, name, "lt-ink", 17, 600))
            out.append(_t(left, yc + 17, f"n = {g['n']:,}", "lt-ink2", 13))
            lines = (("7", -14, "lt-alive"), ("30", 14, "lt-alive30")) if two else ((horizons[0], 0, "lt-alive" if horizons[0] == "7" else "lt-alive30"),)
            for h, dy, dot in lines:
                s = g["survival"][h]
                ys = yc + dy
                out.append(_t(ax0 - 10, ys + 4, f"{h} d", "lt-ink2", 12, anchor="end"))
                if not s.get("observable"):
                    out.append(_t(ax0 + 8, ys + 4, "not followed this long yet", "lt-ink2", 12.5, extra=' font-style="italic"'))
                    continue
                tip = (f"{name}, {h} days: every token sampled had ended before day {h} (95% bound: at most {pct(s['ci_high'])})" if s.get("every_token_ended_before")
                       else f"{name}, {h} days: {pct(s['survival'])} still alive (95% interval {pct(s['ci_low'])} to {pct(s['ci_high'])}; {s['at_risk']:,} tokens followed past day {h})")
                x_lo, x_hi, x = ax(s["ci_low"]), ax(s["ci_high"]), ax(s["survival"])
                out.append(f'<g tabindex="0" data-tip="{html.escape(tip, quote=True)}"><title>{html.escape(tip)}</title>')
                out.append(f'<rect x="{x_lo:.1f}" y="{ys - 3}" width="{max(x_hi - x_lo, 2):.1f}" height="6" rx="3" class="lt-band"/>')
                out.append(f'<circle cx="{x:.1f}" cy="{ys}" r="6.5" class="{dot} lt-ring"/>')
                out.append(f'<rect x="{x_lo - 8:.1f}" y="{ys - 13}" width="{x_hi - x_lo + 16:.1f}" height="26" fill="transparent"/></g>')
                out.append(_t(max(x_hi, x + 6.5) + 9, ys + 5, alive_text(s, short=True), "lt-ink", 14, 600))
            # right panel: one bar, the whole of this launchpad's launches
            horizon = b["bar"]
            if not g["survival"][horizon].get("observable"):
                out.append(_t(bx0 + 8, yc + 4, "not followed this long yet", "lt-ink2", 12.5, extra=' font-style="italic"'))
                continue
            parts = [("alive", g["survival"][horizon]["survival"])] + [(c, g["incidence_exact"][c][horizon] or 0.0) for c in (PULLED, SOLD, SILENT, UNOBSERVED, NEVER)]
            total = sum(v for _, v in parts) or 1.0
            clip = f"clip{bi}_{i}"
            out.append(f'<clipPath id="{clip}"><rect x="{bx0}" y="{yc - 11}" width="{bx1 - bx0}" height="22" rx="4"/></clipPath><g clip-path="url(#{clip})">')
            x = float(bx0)
            labels = []
            for (key, cls, _, ink, label), (_, v) in zip(SEGMENTS, parts):
                w = (bx1 - bx0) * v / total
                if w <= 0:
                    continue
                if key == NEVER:
                    label = f"Never reached ${int(settings['floor_usd']):,}"
                tip = f"{name}, by day {horizon}: {pct(v)} {label[0].lower() + label[1:]}"
                draw_w = max(w - 2, 0.6)   # a 2px gap in the surface colour separates the segments
                out.append(f'<rect x="{x:.2f}" y="{yc - 11}" width="{draw_w:.2f}" height="22" class="{cls}" tabindex="0" data-tip="{html.escape(tip, quote=True)}"><title>{html.escape(tip)}</title></rect>')
                text = pct(v, 0) if v >= 0.10 else pct(v)
                if draw_w >= len(text) * 7.4 + 14:
                    labels.append(_t(x + 7, yc + 4.5, text, "lt-on-dark" if ink == "#ffffff" else "lt-on-light", 12.5, 600))
                x += w
            out.append("</g>")
            out += labels
        y = bottom + 44
        if b["note"]:
            for line in _wrap(b["note"], 150):
                out.append(_t(left, y, line, "lt-ink2", 13, extra=' font-style="italic"'))
                y += 19
            y += 6
        y += 14

    y += 16
    out.append(f'<line x1="{left}" y1="{y - 22}" x2="{right}" y2="{y - 22}" class="lt-axis"/>')
    out.append(_t(left, y, "Data by CoinGecko API", "lt-ink", 15, 700))
    foot = f"Snapshot {meta['snapshot_utc'][:16].replace('T', ' ')} UTC. Definitions were fixed before any outcome was pulled; later changes are dated in METHODS.md."
    out.append(_t(right, y, foot, "lt-ink2", 12.5, anchor="end"))
    height = y + 30
    title = html.escape(headline(results))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" width="{W}" height="{height}" role="img" aria-labelledby="lt-title">'
        f'<title id="lt-title">{title}</title><style>{CSS}</style>'
        f'<rect x="0" y="0" width="{W}" height="{height}" class="lt-bg"/>' + "".join(out) + "</svg>\n"
    )
