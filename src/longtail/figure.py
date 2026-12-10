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


def ordered_launchpads(head: dict) -> list[str]:
    """Named launchpads by 7-day survival, highest first; the pooled rest last."""
    def key(name):
        s = head["launchpads"][name]["survival"]["7"]
        return (name == "other", -(s.get("survival") or -1.0), name)

    return sorted(head["launchpads"], key=key)


def headline(results: dict) -> str:
    """The finding, as a plain reading of the numbers and of the rule fixed in advance."""
    head = results["cells"][results["headline_cell"]]
    floor = int(head["settings"]["floor_usd"])
    named = [n for n in ordered_launchpads(head) if n != "other" and head["launchpads"][n]["survival"]["7"].get("observable")]
    if not named:
        return "No launchpad has been followed for 7 days yet"
    s = {n: head["launchpads"][n]["survival"]["7"]["survival"] for n in named}
    never = head["all"]["incidence_exact"][NEVER]["7"] or 0.0
    tail = f" {pct(never, 0)} of all launches never reached ${floor:,} of real liquidity." if never >= 0.5 else ""
    if len(named) == 1:
        return f"A week after launch, {pct(s[named[0]])} of {display_name(named[0])} tokens still have real liquidity.{tail}"
    best, worst = named[0], named[-1]
    separated = {frozenset(pair) for pair in results["conclusion"].get("separated_pairs", [])}
    if frozenset((best, worst)) in separated:
        return (
            f"A week after launch, {pct(s[best])} of {display_name(best)} tokens still have real liquidity, "
            f"against {pct(s[worst])} on {display_name(worst)}.{tail}"
        )
    return (
        f"A week after launch, {pct(s[worst])} to {pct(s[best])} of tokens still have real liquidity, "
        f"and the data does not separate the launchpads.{tail}"
    )


def _t(x, y, text, cls="lt-ink", size=14, weight=400, anchor="start", extra="") -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{cls}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}"{extra}>{html.escape(text)}</text>'


def build_svg(results: dict) -> str:
    head = results["cells"][results["headline_cell"]]
    meta, settings = results["meta"], head["settings"]
    pads = ordered_launchpads(head)
    simulated = bool(meta.get("simulated"))
    horizon = "30" if all(head["launchpads"][p]["survival"]["30"].get("observable") for p in pads if p != "other") else "7"

    left, right = 56, W - 56
    ax0, ax1 = 336, 640           # left panel scale
    bx0, bx1 = 716, right         # right panel scale
    row_h = 78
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
    y += 0
    lo, hi = meta["launch_window_utc"]
    sub = (
        f"Tokens launched on Solana launchpads between {_date(lo)} and {_date(hi)}. A token is alive while it holds at least "
        f"${int(settings['floor_usd']):,} of real liquidity (SOL or stablecoins actually in its pools) and has traded in the last "
        f"{settings['silence_h']} hours. Kaplan-Meier estimates with 95% intervals; n = {meta['tokens']:,} tokens."
    )
    for line in _wrap(sub, 128):
        out.append(_t(left, y, line, "lt-ink2", 15.5))
        y += 22
    y += 26

    # column headers and the legend of the right panel
    out.append(_t(left, y, "Launchpad", "lt-ink", 14, 600))
    out.append(_t(ax0, y, "Still alive after 7 and 30 days", "lt-ink", 14, 600))
    out.append(_t(bx0, y, f"What became of every launch by day {horizon}", "lt-ink", 14, 600))
    ly = y + 24
    for i, (_, cls, _, _, label) in enumerate(SEGMENTS):
        if label == "Never reached the floor":
            label = f"Never reached ${int(settings['floor_usd']):,}"
        lx = bx0 + (i % 2) * 214
        if i and i % 2 == 0:
            ly += 20
        out.append(f'<rect x="{lx}" y="{ly - 10}" width="11" height="11" rx="2" class="{cls}"/>')
        out.append(_t(lx + 17, ly, label, "lt-ink2", 12.5))
    y = ly + 22
    top = y
    bottom = top + row_h * len(pads)

    # scales
    reach = max(
        [head["launchpads"][p]["survival"][h].get("ci_high", 0.0) for p in pads for h in ("7", "30") if head["launchpads"][p]["survival"][h].get("observable")] or [0.01]
    )
    amax, astep = _nice_max(reach * 1.25)
    ax = lambda v: ax0 + (ax1 - ax0) * min(v, amax) / amax  # noqa: E731
    bxs = lambda v: bx0 + (bx1 - bx0) * v                    # noqa: E731
    k = 0
    while k * astep <= amax + 1e-9:
        v = k * astep
        cls = "lt-axis" if k == 0 else "lt-grid"
        out.append(f'<line x1="{ax(v):.1f}" y1="{top}" x2="{ax(v):.1f}" y2="{bottom}" class="{cls}"/>')
        out.append(_t(ax(v), bottom + 20, "0" if k == 0 else pct(v, 0 if astep >= 0.01 else 1 if astep >= 0.005 else 2), "lt-ink2", 12, anchor="middle"))
        k += 1
    for v in (0, 0.25, 0.5, 0.75, 1.0):
        out.append(f'<line x1="{bxs(v):.1f}" y1="{top}" x2="{bxs(v):.1f}" y2="{bottom}" class="{"lt-axis" if v == 0 else "lt-grid"}"/>')
        out.append(_t(bxs(v), bottom + 20, "0" if v == 0 else f"{int(v * 100)}%", "lt-ink2", 12, anchor="middle" if v < 1 else "end"))

    for i, pad in enumerate(pads):
        g = head["launchpads"][pad]
        yc = top + row_h * i + row_h / 2
        if i:
            out.append(f'<line x1="{left}" y1="{top + row_h * i}" x2="{right}" y2="{top + row_h * i}" class="lt-rule"/>')
        out.append(_t(left, yc - 3, display_name(pad), "lt-ink", 17, 600))
        out.append(_t(left, yc + 17, f"n = {g['n']:,}", "lt-ink2", 13))
        for h, dy, dot in (("7", -14, "lt-alive"), ("30", 14, "lt-alive30")):
            s = g["survival"][h]
            ys = yc + dy
            out.append(_t(ax0 - 10, ys + 4, f"{h} d", "lt-ink2", 12, anchor="end"))
            if not s.get("observable"):
                out.append(_t(ax0 + 8, ys + 4, "not followed this long yet", "lt-ink2", 12.5, extra=' font-style="italic"'))
                continue
            tip = f"{display_name(pad)}, {h} days: {pct(s['survival'])} still alive (95% interval {pct(s['ci_low'])} to {pct(s['ci_high'])}; {s['at_risk']:,} tokens followed past day {h})"
            x_lo, x_hi, x = ax(s["ci_low"]), ax(s["ci_high"]), ax(s["survival"])
            out.append(f'<g tabindex="0" data-tip="{html.escape(tip, quote=True)}"><title>{html.escape(tip)}</title>')
            out.append(f'<rect x="{x_lo:.1f}" y="{ys - 3}" width="{max(x_hi - x_lo, 2):.1f}" height="6" rx="3" class="lt-band"/>')
            out.append(f'<circle cx="{x:.1f}" cy="{ys}" r="6.5" class="{dot} lt-ring"/>')
            out.append(f'<rect x="{x_lo - 8:.1f}" y="{ys - 13}" width="{x_hi - x_lo + 16:.1f}" height="26" fill="transparent"/></g>')
            out.append(_t(max(x_hi, x + 6.5) + 9, ys + 5, pct(s["survival"]), "lt-ink", 14, 600))
        # right panel: one bar, the whole of this launchpad's launches
        if not g["survival"][horizon].get("observable"):
            out.append(_t(bx0 + 8, yc + 4, "not followed this long yet", "lt-ink2", 12.5, extra=' font-style="italic"'))
            continue
        parts = [("alive", g["survival"][horizon]["survival"])] + [(c, g["incidence_exact"][c][horizon] or 0.0) for c in (PULLED, SOLD, SILENT, UNOBSERVED, NEVER)]
        total = sum(v for _, v in parts) or 1.0
        clip = f"clip{i}"
        out.append(f'<clipPath id="{clip}"><rect x="{bx0}" y="{yc - 11}" width="{bx1 - bx0}" height="22" rx="4"/></clipPath><g clip-path="url(#{clip})">')
        x = float(bx0)
        labels = []
        for (key, cls, _, ink, label), (_, v) in zip(SEGMENTS, parts):
            w = (bx1 - bx0) * v / total
            if w <= 0:
                continue
            if key == NEVER:
                label = f"Never reached ${int(settings['floor_usd']):,}"
            tip = f"{display_name(pad)}, by day {horizon}: {pct(v)} {label[0].lower() + label[1:]}"
            draw_w = max(w - 2, 0.6)   # a 2px gap in the surface colour separates the segments
            out.append(f'<rect x="{x:.2f}" y="{yc - 11}" width="{draw_w:.2f}" height="22" class="{cls}" tabindex="0" data-tip="{html.escape(tip, quote=True)}"><title>{html.escape(tip)}</title></rect>')
            text = pct(v, 0) if v >= 0.10 else pct(v)
            if draw_w >= len(text) * 7.4 + 14:
                labels.append(_t(x + 7, yc + 4.5, text, "lt-on-dark" if ink == "#ffffff" else "lt-on-light", 12.5, 600))
            x += w
        out.append("</g>")
        out += labels

    y = bottom + 58
    out.append(f'<line x1="{left}" y1="{y - 22}" x2="{right}" y2="{y - 22}" class="lt-axis"/>')
    out.append(_t(left, y, "Data by CoinGecko API", "lt-ink", 15, 700))
    foot = f"Snapshot {meta['snapshot_utc'][:16].replace('T', ' ')} UTC. Definitions and tests were fixed before any data was pulled."
    out.append(_t(right, y, foot, "lt-ink2", 12.5, anchor="end"))
    height = y + 30
    title = html.escape(headline(results))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" width="{W}" height="{height}" role="img" aria-labelledby="lt-title">'
        f'<title id="lt-title">{title}</title><style>{CSS}</style>'
        f'<rect x="0" y="0" width="{W}" height="{height}" class="lt-bg"/>' + "".join(out) + "</svg>\n"
    )
