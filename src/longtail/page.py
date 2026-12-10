"""The public page: one static HTML file built from the results file and the register of checks.

Nothing on the page is typed in by hand except definitions and limits. Every
number is read from `results/results.json` or `checks/register.json`, so the
page cannot drift from what the pipeline produced.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

from .checks import TITLES
from .figure import NAMES, build_svg, display_name, headline, ordered_launchpads, pct
from .lifecycle import NEVER, PULLED, SILENT, SOLD, UNOBSERVED

CAUSE_NAMES = {
    NEVER: "Never reached the floor",
    SOLD: "Sold down",
    PULLED: "Liquidity pulled",
    UNOBSERVED: "Liquidity gone, cause not seen",
    SILENT: "Trading stopped",
}
STATUS_WORDS = {
    "passed": ("✓", "Passed"),
    "failed": ("✕", "Failed"),
    "running": ("◔", "Running"),
    "pending": ("◷", "Waiting"),
    "not_run": ("○", "Not run yet"),
}

CSS = """
:root{
  --paper:#edf3ea; --sheet:#ffffff; --ink:#14201a; --ink2:#55635b; --rule:#c9d3cc; --link:#1b5cad; --mark:#fff4c2;
  --lt-surface:#ffffff; --lt-ink:#14201a; --lt-ink2:#55635b; --lt-grid:#e4e8e5; --lt-axis:#bcc4bf;
  --lt-alive:#257de0; --lt-alive30:#0f4a96; --lt-band:#b6d5f8; --lt-pulled:#f47230; --lt-sold:#00b894;
  --lt-silent:#f2a600; --lt-unseen:#8a8f8c; --lt-never:#cdd2cf;
  color-scheme:light;
}
@media (prefers-color-scheme:dark){
  :root{
    --paper:#0e1411; --sheet:#161d19; --ink:#e8eeea; --ink2:#9aa69f; --rule:#2c3731; --link:#84b9f3; --mark:#4a3f10;
    --lt-surface:#161d19; --lt-ink:#e8eeea; --lt-ink2:#9aa69f; --lt-grid:#27302b; --lt-axis:#3b4640;
    --lt-alive:#338ced; --lt-alive30:#9dc8f7; --lt-band:#1b4f8f; --lt-pulled:#e76624; --lt-sold:#00a888;
    --lt-silent:#d28e05; --lt-unseen:#7b827e; --lt-never:#3a443f;
    color-scheme:dark;
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font-family:Newsreader,Georgia,'Times New Roman',serif;font-size:18px;line-height:1.62}
a{color:var(--link);text-underline-offset:.16em}
a:focus-visible,summary:focus-visible,[tabindex]:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.wrap{max-width:1232px;margin:0 auto;padding:0 16px 96px}
.mast{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 32px;padding:20px 56px 0;font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-size:14px;color:var(--ink2)}
.mast b{font-stretch:125%;font-weight:700;color:var(--ink);font-size:15px}
h1,h2,h3,table,.note,.fig-links,.register,figcaption,.empty{font-family:Archivo,'Helvetica Neue',Arial,sans-serif}
h1{font-size:clamp(28px,4.2vw,44px);line-height:1.08;font-weight:700;font-stretch:112%;letter-spacing:-.012em;margin:44px 56px 12px;max-width:21ch}
.lede{margin:0 56px 28px;max-width:60ch;font-size:21px;line-height:1.45;color:var(--ink2)}
.sheet{background:var(--sheet);border:1px solid var(--rule);border-radius:3px}
figure{margin:0}
.fig{overflow-x:auto}
.fig svg{display:block;width:100%;height:auto;min-width:860px}
.fig-links{display:flex;flex-wrap:wrap;gap:6px 28px;padding:10px 56px 14px;font-size:14px;border-top:1px solid var(--rule)}
section{padding:0 56px;margin-top:64px}
h2{font-size:25px;line-height:1.2;font-weight:700;font-stretch:108%;margin:0 0 14px}
h3{font-size:16px;font-weight:600;margin:28px 0 6px}
p,ul,ol,dl{max-width:66ch;margin:0 0 16px}
li{margin-bottom:6px}
dt{font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-weight:600;font-size:16px;margin-top:14px}
dd{margin:2px 0 0}
.scroll{overflow-x:auto;margin:0 -8px 18px;padding:0 8px}
table{border-collapse:collapse;font-size:14.5px;line-height:1.35;font-variant-numeric:tabular-nums;width:100%}
th,td{text-align:right;padding:8px 12px;border-bottom:1px solid var(--rule);vertical-align:top;white-space:nowrap}
th:first-child,td:first-child{text-align:left;padding-left:0}
thead th{font-weight:600;color:var(--ink2);border-bottom:1px solid var(--ink2);vertical-align:bottom;white-space:normal}
td small,th small{display:block;color:var(--ink2);font-size:12.5px;font-weight:400}
tr.head-cell td{background:var(--mark)}
.note{font-size:14px;color:var(--ink2);max-width:80ch}
.register{list-style:none;padding:0;margin:0;max-width:none;border-top:1px solid var(--ink2)}
.register li{display:grid;grid-template-columns:2.2em minmax(0,1fr) 9.5em;gap:4px 16px;padding:16px 0;border-bottom:1px solid var(--rule);margin:0}
.register .id{font-weight:700;font-size:19px}
.register .what{font-weight:600;font-size:16px}
.register .res{font-family:Newsreader,Georgia,serif;font-size:17px;line-height:1.5;margin-top:4px;max-width:68ch}
.register .st{font-size:14px;font-weight:600;text-align:right;white-space:nowrap}
.register .st span{font-weight:400;display:block;color:var(--ink2);font-size:12.5px}
.empty{padding:56px;font-size:17px;line-height:1.5}
.empty h2{font-size:30px;max-width:24ch}
.empty p{max-width:62ch;font-family:Newsreader,Georgia,serif;font-size:19px}
.sim{background:#b3261e;color:#fff;font-family:Archivo,Arial,sans-serif;font-weight:700;padding:10px 24px;text-align:center}
#tip{position:fixed;z-index:9;pointer-events:none;background:var(--ink);color:var(--paper);font:500 13.5px/1.35 Archivo,Arial,sans-serif;padding:7px 10px;border-radius:3px;max-width:320px;display:none}
footer{margin:72px 56px 0;padding-top:18px;border-top:1px solid var(--ink2);font-family:Archivo,Arial,sans-serif;font-size:14px;color:var(--ink2);display:flex;flex-wrap:wrap;gap:6px 32px;justify-content:space-between}
footer b{color:var(--ink)}
@media (max-width:720px){
  .mast,h1,.lede,section,.fig-links,footer,.sim{padding-left:16px;padding-right:16px;margin-left:0;margin-right:0}
  h1{margin-top:28px} .empty{padding:28px 16px} body{font-size:17px}
  .register li{grid-template-columns:1.8em minmax(0,1fr)} .register .st{grid-column:2;text-align:left}
}
"""

JS = """
(function(){
  var tip=document.getElementById('tip'); if(!tip) return;
  function show(el,x,y){tip.textContent=el.getAttribute('data-tip');tip.style.display='block';
    var w=tip.offsetWidth,h=tip.offsetHeight;
    tip.style.left=Math.max(8,Math.min(x+14,innerWidth-w-8))+'px';tip.style.top=Math.max(8,y-h-12)+'px';}
  function hide(){tip.style.display='none';}
  document.querySelectorAll('[data-tip]').forEach(function(el){
    el.addEventListener('pointermove',function(e){show(el,e.clientX,e.clientY);});
    el.addEventListener('pointerleave',hide);
    el.addEventListener('focus',function(){var r=el.getBoundingClientRect();show(el,r.left+r.width/2,r.top);});
    el.addEventListener('blur',hide);
    var t=el.querySelector('title'); if(t) t.remove();
  });
})();
"""


def e(x) -> str:
    return html.escape(str(x))


def _day(ts: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, timezone.utc).strftime("%-d %b %Y")


def _ci(s: dict) -> str:
    if not s.get("observable"):
        return "<td>not followed this long yet</td>"
    return f"<td><b>{pct(s['survival'])}</b><small>{pct(s['ci_low'])} to {pct(s['ci_high'])}, {s['at_risk']:,} followed further</small></td>"


def _numbers_table(results: dict) -> str:
    head = results["cells"][results["headline_cell"]]
    order = (NEVER, SOLD, PULLED, UNOBSERVED, SILENT)
    alive, causes = [], []
    for pad in ordered_launchpads(head) + ["__all__"]:
        g = head["all"] if pad == "__all__" else head["launchpads"][pad]
        name = "All launchpads together" if pad == "__all__" else display_name(pad)
        alive.append(f"<tr><td>{e(name)}</td><td>{g['n']:,}</td>{_ci(g['survival']['7'])}{_ci(g['survival']['30'])}</tr>")
        cells = []
        for c in order:
            v7, v30 = g["incidence_exact"][c]["7"], g["incidence_exact"][c]["30"]
            cells.append(f"<td>{pct(v7) if v7 is not None else 'n/a'}<small>{pct(v30) if v30 is not None else 'n/a'} by day 30</small></td>")
        causes.append(f"<tr><td>{e(name)}</td>{''.join(cells)}</tr>")
    cause_heads = "".join(f"<th>{e(CAUSE_NAMES[c])}<small>by day 7</small></th>" for c in order)
    return (
        '<div class="scroll"><table><thead><tr><th>Launchpad</th><th>Tokens</th><th>Alive after 7 days<small>95% interval</small></th>'
        f'<th>Alive after 30 days<small>95% interval</small></th></tr></thead><tbody>{"".join(alive)}</tbody></table></div>'
        "<h3>How the rest ended</h3>"
        f'<div class="scroll"><table><thead><tr><th>Launchpad</th>{cause_heads}</tr></thead><tbody>{"".join(causes)}</tbody></table></div>'
    )


def _sensitivity(results: dict) -> str:
    cells, head_key = results["cells"], results["headline_cell"]
    pads = [p for p in ordered_launchpads(cells[head_key]) if p != "other"]
    rows = []
    order = sorted(cells, key=lambda k: (k != head_key, cells[k]["settings"]["anomalous_included"], cells[k]["settings"]["floor_usd"], cells[k]["settings"]["silence_h"]))
    for key in order:
        c, s = cells[key], cells[key]["settings"]
        tds = [
            f"<td>${int(s['floor_usd']):,}, {s['silence_h']} h, flagged trades {'counted' if s['anomalous_included'] else 'left out'}"
            + ("<small>the headline definition</small>" if key == head_key else "") + "</td>"
        ]
        for p in pads:
            g = c["launchpads"].get(p)
            s7 = g["survival"]["7"] if g else {}
            s30 = g["survival"]["30"] if g else {}
            tds.append(f"<td>{pct(s7['survival']) if s7.get('observable') else 'n/a'}<small>{pct(s30['survival']) if s30.get('observable') else 'n/a'} at 30 d</small></td>")
        tds.append(f"<td>{' › '.join(display_name(p) for p in c['ordering_30d']) or 'n/a'}</td>")
        lr = c["logrank"]
        tds.append(f"<td>{'p < 0.001' if lr and lr['overall_p'] < 0.001 else ('p = %.3f' % lr['overall_p'] if lr else 'n/a')}</td>")
        rows.append(f'<tr{" class=head-cell" if key == head_key else ""}>' + "".join(tds) + "</tr>")
    heads = "".join(f"<th>{e(display_name(p))}<small>alive at 7 d</small></th>" for p in pads)
    con = results["conclusion"]
    sep = con.get("separated_pairs") or []
    if sep:
        verdict = "Pairs that differ under every definition tried: " + "; ".join(f"{display_name(a)} and {display_name(b)}" for a, b in sep) + "."
    else:
        verdict = "No pair of launchpads differs under every definition tried: the data does not separate the launchpads."
    flips = len(con.get("cells_where_30d_ordering_differs", []))
    return (
        f"<p>{e(verdict)} The ranking at 30 days differs from the headline ranking in {flips} of {con['cells_checked']} definitions. "
        "Two launchpads are called different only if their curves differ significantly (log-rank, Holm-corrected, 0.05) and their order at 30 days never flips.</p>"
        f'<div class="scroll"><table><thead><tr><th>Floor, silence window, flagged trades</th>{heads}<th>Order at 30 days</th><th>Log-rank, all launchpads</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


def _audit(results: dict) -> str:
    a = results.get("audit") or {}
    head = results["cells"][results["headline_cell"]]["all"]
    items = []
    if a.get("sampled_tokens") is not None:
        ex = a.get("excluded") or {}
        items.append(
            f"{a['cohort_tokens']:,} launches were listed in the launch windows, {a['sampled_tokens']:,} were drawn for analysis and {a['analysed_tokens']:,} were analysed. "
            + ("None was left out." if not ex else "Left out: " + "; ".join(f"{n:,} ({e(r)})" for r, n in ex.items()) + ".")
        )
    q = a.get("launch_pool_quote_assets")
    if q:
        items.append(f"{q['not_counted_tokens']:,} tokens launched against an asset that is not counted as real liquidity (another launchpad coin, for example). They can only ever show as never reaching the floor.")
    if "tokens_reconciled_with_reported_balance" in a:
        items.append(
            f"{a['tokens_with_pools_lacking_liquidity_rows']:,} tokens have a pool on a DEX with no deposit or withdrawal rows; for {a['tokens_reconciled_with_reported_balance']:,} of them the rebuilt balance was off by more than $100 and was corrected to the reported balance, dated as late as the rows allow."
        )
    g = a.get("gap_to_reported_balance_usd") or {}
    if g.get("tokens_compared"):
        items.append(f"Rebuilt liquidity against the balance CoinGecko reports at the snapshot, over {g['tokens_compared']:,} tokens: median gap ${g['median']:,.0f}, 90th percentile ${g['p90']:,.0f}, {pct(g['share_over_500'])} of tokens off by more than $500.")
    lt = a.get("last_trade_time_rows_vs_status") or {}
    if lt.get("tokens_compared"):
        items.append(f"Last trade time in the trade rows matches the token's reported last trade within a minute for {pct(lt['share_within_60s'])} of {lt['tokens_compared']:,} tokens.")
    if "cause_decided_by_larger_share" in head:
        items.append(f"For {head['cause_decided_by_larger_share']:,} ended tokens neither withdrawals nor selling explained more than half of the fall; the larger share decided the cause.")
    r7 = head.get("counted_alive_at_7d_but_not_alive_that_day")
    if r7 and r7["counted"]:
        items.append(f"{r7['not_alive_that_day']:,} of the {r7['counted']:,} tokens counted as alive past day 7 were not alive on day 7 itself: they had dropped out and came back later.")
    v = (results.get("variants") or {}).get("committed_quote_list")
    if v:
        vm = (results.get("variants") or {}).get("committed_quote_list_meta") or {}
        changed = f" The outcome of {vm['tokens_with_a_different_outcome']:,} of {vm['tokens_compared']:,} tokens differs from the headline." if vm else ""
        items.append("With only the six quote assets first listed (SOL and five stablecoins): " + "; ".join(f"{display_name(p)} {pct(x['7']) if x.get('7') is not None else 'n/a'} alive at 7 days" for p, x in v.items()) + "." + changed)
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>" if items else "<p>Nothing recorded yet.</p>"


def _register(reg: dict) -> str:
    rows = []
    for key in sorted(TITLES):
        c = reg.get(key) or {"title": TITLES[key], "status": "not_run", "result": "Not run yet.", "updated_utc": ""}
        icon, word = STATUS_WORDS[c["status"]]
        ev = f' <a href="{e(c["evidence"])}">Evidence</a>' if c.get("evidence") else ""
        rows.append(
            f'<li><span class="id">{key}</span><div><div class="what">{e(c["title"])}</div><div class="res">{e(c["result"])}{ev}</div></div>'
            f'<div class="st">{icon} {word}<span>{e(c.get("updated_utc", "")[:10])}</span></div></li>'
        )
    return f'<ol class="register">{"".join(rows)}</ol>'


def _history(history: list[dict]) -> str:
    if not history:
        return "<p>No runs recorded yet.</p>"
    pads = sorted({p for h in history for p in h.get("alive_7d", {})})
    head = "".join(f"<th>{e(display_name(p))}<small>alive at 7 d</small></th>" for p in pads)
    rows = "".join(
        f"<tr><td>{e(h['snapshot_utc'][:16].replace('T', ' '))} UTC</td><td>{h['tokens']:,}</td>"
        + "".join(f"<td>{pct(h['alive_7d'][p]) if h['alive_7d'].get(p) is not None else 'n/a'}</td>" for p in pads)
        + "</tr>"
        for h in history[-14:][::-1]
    )
    return f'<div class="scroll"><table><thead><tr><th>Snapshot</th><th>Tokens</th>{head}</tr></thead><tbody>{rows}</tbody></table></div>'


DEFINITIONS = """
<dl>
<dt>Token, not pool</dt><dd>The unit is the token. Moving from a bonding curve to a DEX pool is not a death.</dd>
<dt>Launch</dt><dd>The creation of the token's first pool on a launchpad.</dd>
<dt>Real liquidity</dt><dd>The dollar value of the outside money actually sitting in the token's pools: SOL, stablecoins and other independent assets. The token's own side and a bonding curve's virtual reserves do not count. It is rebuilt from every trade and every deposit or withdrawal, not read from a reserve total.</dd>
<dt>Alive</dt><dd>At least {floor} of real liquidity, and a trade that CoinGecko does not flag as anomalous in the last {window} hours.</dd>
<dt>Ended</dt><dd>Not alive at the snapshot and never alive again before it. The end is the last moment the token was alive. A token still alive at the cut-off counts as observed alive up to that age and no further.</dd>
<dt>Never reached the floor</dt><dd>Real liquidity stayed under {floor} for the token's whole life.</dd>
<dt>Sold down</dt><dd>Fell under the floor while still trading, and net selling explains most of the fall.</dd>
<dt>Liquidity pulled</dt><dd>Fell under the floor while still trading, and liquidity-provider withdrawals explain most of the fall.</dd>
<dt>Liquidity gone, cause not seen</dt><dd>Fell under the floor, selling does not explain it, and the pool is on a DEX whose withdrawals are not in the data.</dd>
<dt>Trading stopped</dt><dd>The liquidity was still there at the last trade, and nobody traded for {window} hours after it.</dd>
</dl>
"""

LIMITS = """
<ul>
<li>The result covers tokens CoinGecko indexes. Check a measures how many launches that misses.</li>
<li>Deposits and withdrawals are in the data only for PumpSwap and Meteora DAMM v2, and only from May 2026. Elsewhere a withdrawal can be detected from the balance reported today, but not dated; it is dated as late as the trade rows allow, which can only lengthen a token's recorded life.</li>
<li>A token paired with another launchpad coin holds no real liquidity under these definitions, whatever its price says.</li>
<li>A token that drops out and comes back is counted as alive in between. The section above says how many did.</li>
<li>One curve per launchpad pools tokens launched on different days. If the odds of dying shifted during the launch window, the curve averages over that.</li>
<li>Tokens that reach the floor only after the snapshot are recorded as never having reached it for now. Each daily rerun corrects those it can see.</li>
<li>Minute candles and top-holder lists are not used. No definition here depends on price or on who holds a token.</li>
</ul>
"""


def build_page(results: dict | None, register: dict, history: list[dict], *, repo_url: str | None = None, methods_url: str | None = None) -> str:
    methods_url = methods_url or (f"{repo_url}/blob/main/METHODS.md" if repo_url else "METHODS.md")
    repo_link = f'<a href="{e(repo_url)}">Code, raw-data manifest and methods</a>' if repo_url else ""
    if results:
        head = results["cells"][results["headline_cell"]]
        meta, st = results["meta"], head["settings"]
        title = headline(results)
        stamp = f"Last rebuilt {meta['snapshot_utc'][:16].replace('T', ' ')} UTC, from stored CoinGecko API responses"
        sim = '<div class="sim">Simulated data. A layout rehearsal with planted outcomes, not a result.</div>' if meta.get("simulated") else ""
        figure = (
            f'<figure class="sheet"><div class="fig">{build_svg(results)}</div>'
            '<div class="fig-links"><a href="figure.svg" download>Save the figure (SVG)</a><a href="figure.png" download>Save the figure (PNG)</a>'
            '<a href="results.json">Every number on this page (JSON)</a><a href="#numbers">Read it as a table</a></div></figure>'
        )
        defs = DEFINITIONS.format(floor=f"${int(st['floor_usd']):,}", window=st["silence_h"])
        body = f"""
<section id="numbers"><h2>The numbers</h2>
<p>Each share is a Kaplan-Meier estimate with its 95% interval and the number of tokens followed beyond that day. The cause columns are cumulative incidence: the share of all launches that had ended that way by day 7 and by day 30.</p>
{_numbers_table(results)}
<p class="note">Tokens launched from {e(_day(meta['launch_window_utc'][0]))} to {e(_day(meta['launch_window_utc'][1]))}. Launchpads with fewer than {meta['min_tokens_for_own_curve']} tokens are pooled{': ' + ', '.join(e(display_name(p)) for p in meta['pooled_as_other']) if meta['pooled_as_other'] else ' (none were)'}.</p>
</section>
<section><h2>What counts as alive</h2>{defs}<p>These definitions, the tests and the rule for calling two launchpads different were <a href="{e(methods_url)}">written down and committed</a> before any outcome data was pulled. Later changes are listed there with their dates and reasons.</p></section>
<section><h2>Under other definitions</h2>{_sensitivity(results)}</section>
"""
        audit = f'<section><h2>What did not reconcile</h2>{_audit(results)}</section>'
        description = title
    else:
        stamp, sim = "No result yet", ""
        figure = (
            '<div class="sheet empty"><h2>No result yet</h2>'
            "<p>The definitions and tests are fixed and the pipeline has been rehearsed end to end on simulated tokens. "
            "No real token's outcome has been pulled: that starts when the CoinGecko Analyst key for the hackathon arrives, "
            "and the first numbers appear here the same day.</p>"
            "<p>Until then this page shows only what has actually been done: the method, and the checks below.</p></div>"
        )
        defs = DEFINITIONS.format(floor="$5,000", window=24)
        body = f'<section><h2>What will count as alive</h2>{defs}<p>These definitions, the tests and the rule for calling two launchpads different were <a href="{e(methods_url)}">written down and committed</a> before any outcome data was pulled.</p></section>'
        audit = ""
        description = "Of tokens launched on Solana launchpads, the share that still has real liquidity 7 and 30 days later, by launchpad."
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Long Tail life table: how long Solana launchpad tokens keep real liquidity</title>
<meta name="description" content="{e(description)}">
<meta property="og:title" content="Long Tail life table"><meta property="og:description" content="{e(description)}"><meta property="og:image" content="figure.png"><meta name="twitter:card" content="summary_large_image">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@100..125,400..700&family=Newsreader:ital,opsz,wght@0,6..72,400..600;1,6..72,400..600&display=swap" rel="stylesheet">
<style>{CSS}</style></head>
<body>{sim}<div class="wrap">
<div class="mast"><b>Long Tail life table</b><span>{e(stamp)}</span></div>
<h1>How long do Solana launchpad tokens keep real liquidity?</h1>
<p class="lede">A life table for tokens: of everything launched on Solana launchpads, the share that still holds real liquidity 7 and 30 days later, by launchpad, and what ended the rest.</p>
{figure}
{body}
<section><h2>Checks</h2>
<p>None of these is marked by the people who built this. Each compares the result with something outside it, and a check that fails is listed as failed.</p>
{_register(register)}</section>
{audit}
<section><h2>Limits</h2>{LIMITS}</section>
<section><h2>Rebuild it</h2>
<p>Every API response is stored unchanged with its SHA-256 hash. The numbers on this page are rebuilt from those stored responses each day by a scheduled job, and on every change by a second job that fails if any number differs from the published file.</p>
{_history(history)}
<p>{repo_link}</p></section>
<footer><b>Data by CoinGecko API</b><span>Checks use Solana RPC, a block explorer and Dune; they never produce a published number.</span></footer>
</div><div id="tip" role="tooltip"></div><script>{JS}</script></body></html>
"""


def write_site(out_dir: str | Path, results_path: str | Path = "results/results.json", register_path: str | Path = "checks/register.json", history_path: str | Path = "results/history.jsonl", repo_url: str | None = None) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    results = json.loads(Path(results_path).read_text()) if Path(results_path).exists() else None
    register = json.loads(Path(register_path).read_text()) if Path(register_path).exists() else {}
    history = [json.loads(line) for line in Path(history_path).read_text().splitlines()] if Path(history_path).exists() else []
    (out / "index.html").write_text(build_page(results, register, history, repo_url=repo_url))
    if results:
        (out / "figure.svg").write_text(build_svg(results))
        (out / "results.json").write_text(json.dumps(results, sort_keys=True))
    (out / ".nojekyll").write_text("")
    return out / "index.html"
