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
from .figure import NAMES, _span, build_svg, chain_block, display_name, headline, ordered_launchpads, pct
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
  --lt-silent:#f2a600; --lt-unseen:#8a8f8c; --lt-never:#cdd2cf; --lt-lost:#6e7b74; --lt-field:#dde3df; --good:#1a7a3f; --bad:#b3261e;
  color-scheme:light;
}
@media (prefers-color-scheme:dark){
  :root{
    --paper:#0e1411; --sheet:#161d19; --ink:#e8eeea; --ink2:#9aa69f; --rule:#2c3731; --link:#84b9f3; --mark:#4a3f10;
    --lt-surface:#161d19; --lt-ink:#e8eeea; --lt-ink2:#9aa69f; --lt-grid:#27302b; --lt-axis:#3b4640;
    --lt-alive:#338ced; --lt-alive30:#9dc8f7; --lt-band:#1b4f8f; --lt-pulled:#e76624; --lt-sold:#00a888;
    --lt-silent:#d28e05; --lt-unseen:#7b827e; --lt-never:#3a443f; --lt-lost:#8d9a93; --lt-field:#29332e; --good:#5cc98a; --bad:#f2786d;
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
.hero{display:grid;grid-template-columns:minmax(0,1fr) minmax(280px,480px);gap:36px 64px;align-items:center;padding:48px 56px 44px;margin:0 0 8px}
.hero p{max-width:none}
.hero-pop{font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-size:19px;line-height:1.3;font-weight:600;margin:0}
.hero-num{font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-weight:700;font-stretch:125%;font-size:clamp(88px,11vw,156px);line-height:.92;letter-spacing:-.025em;margin:10px 0 8px}
.hero-says{font-size:25px;line-height:1.3;margin:0 0 28px;max-width:20ch !important}
.stops{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
.stops button{display:grid;gap:1px;min-width:78px;padding:7px 12px 8px;border:1px solid var(--rule);border-radius:6px;background:transparent;color:var(--ink);font-family:Archivo,'Helvetica Neue',Arial,sans-serif;text-align:left;cursor:pointer}
.stops button span{font-size:13px;line-height:1.3;color:var(--ink2)}
.stops button b{font-size:19px;line-height:1.2;font-weight:700;font-variant-numeric:tabular-nums}
.stops button:hover{border-color:var(--ink2)}
.stops button[aria-pressed=true]{border-color:var(--ink);box-shadow:inset 0 0 0 1px var(--ink)}
.stops button:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.hero-note{font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-size:13.5px;color:var(--ink2);margin:0 0 20px;min-height:1.4em}
.hero-src{font-size:15.5px;line-height:1.5;color:var(--ink2);margin:0}
.field{margin:0}
.field canvas{display:block;width:100%;height:auto;aspect-ratio:1/1}
#field:not(.js) canvas{display:none}
.key{list-style:none;display:flex;flex-wrap:wrap;gap:4px 20px;padding:0;margin:14px 0 0;max-width:none;font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-size:13.5px;color:var(--ink2)}
.key li{margin:0}
.key i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:7px;vertical-align:-1px}
.k-alive{background:var(--lt-alive)} .k-lost{background:var(--lt-lost)} .k-never{background:var(--lt-field)}
.causes{font-size:15.5px;line-height:1.5;color:var(--ink2);margin:10px 0 0}
table.life td{font-size:16px}
table.life th.span{text-align:center;border-bottom:1px solid var(--rule)}
table.life td.nyet{color:var(--ink2);font-size:13.5px;font-style:italic}
table.life tr.total td{font-weight:600;border-top:1px solid var(--ink2)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap}
.fig-head{margin-bottom:18px}
details.more{margin:0 0 18px}
details.more summary{cursor:pointer;font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-size:15px;font-weight:600;color:var(--link);margin:0 0 10px}
.tally{font-family:Archivo,'Helvetica Neue',Arial,sans-serif;font-size:15px}
.register .st-passed{color:var(--good)} .register .st-failed{color:var(--bad)}
@media (max-width:860px){.hero{grid-template-columns:1fr;padding:28px 16px 24px}}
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
(function(){
  var root=document.getElementById('field'),dat=document.getElementById('field-data');
  if(!root||!dat) return;
  var cv=root.querySelector('canvas'),ctx=cv&&cv.getContext&&cv.getContext('2d'); if(!ctx) return;
  var D=JSON.parse(dat.textContent),stops=D.stops,held=D.held,N=100,M=N*N,i,j,k;
  root.classList.add('js');
  var pos=new Uint16Array(M),seed=20261203;
  function rnd(){seed=(seed+0x6D2B79F5)|0;var t=Math.imul(seed^(seed>>>15),1|seed);t=(t+Math.imul(t^(t>>>7),61|t))^t;return((t^(t>>>14))>>>0)/4294967296;}
  for(i=0;i<M;i++)pos[i]=i;
  for(i=M-1;i>0;i--){j=Math.floor(rnd()*(i+1));k=pos[i];pos[i]=pos[j];pos[j]=k;}
  var num=root.querySelector('[data-num]'),says=root.querySelector('[data-says]'),note=root.querySelector('[data-note]'),btns=[].slice.call(root.querySelectorAll('.stops button'));
  var cur=stops[0].n,raf=0,fin=0,timer=0,auto=true,reduce=!!(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches);
  function css(n){return getComputedStyle(root).getPropertyValue(n).trim();}
  function draw(alive){
    var w=cv.width,c=w/N,gap=Math.max(1,Math.round(c*.18)),cA=css('--lt-alive'),cL=css('--lt-lost'),cN=css('--lt-field'),r,p,x,y;
    ctx.clearRect(0,0,w,w);
    function sq(p){x=Math.round((p%N)*c);y=Math.round(((p/N)|0)*c);ctx.fillRect(x,y,Math.round(((p%N)+1)*c)-x-gap,Math.round((((p/N)|0)+1)*c)-y-gap);}
    ctx.fillStyle=cN;for(r=held;r<M;r++)sq(pos[r]);
    for(r=0;r<held;r++){ctx.fillStyle=r<alive?cA:cL;sq(pos[r]);}
    if(alive>0&&alive<=25){ctx.strokeStyle=cA;ctx.lineWidth=Math.max(1,c*.3);
      for(r=0;r<alive;r++){p=pos[r];ctx.beginPath();ctx.arc((p%N+.5)*c,(((p/N)|0)+.5)*c,c*2.6,0,6.2832);ctx.stroke();}}
  }
  function size(){var w=Math.round((cv.clientWidth||480)*(window.devicePixelRatio||1));if(cv.width!==w){cv.width=w;cv.height=w;}draw(cur);}
  function show(i,animate){
    var s=stops[i],from=cur,to=s.n,t0;
    btns.forEach(function(b){b.setAttribute('aria-pressed',String(+b.getAttribute('data-i')===i));});
    says.textContent=s.says;note.textContent=s.note;cv.setAttribute('aria-label',s.aria);
    cancelAnimationFrame(raf);clearTimeout(fin);
    function done(){cancelAnimationFrame(raf);cur=to;num.textContent=s.shown;draw(cur);}
    if(!animate||reduce||from===to){done();return;}
    fin=setTimeout(done,950);                                   /* the end state does not wait on animation frames */
    t0=performance.now();
    (function step(t){var x=Math.min(1,Math.max(0,(t-t0)/900)),y=1-Math.pow(1-x,3);cur=Math.round(from+(to-from)*y);
      num.textContent=x<1?cur.toLocaleString('en-US'):s.shown;draw(cur);if(x<1)raf=requestAnimationFrame(step);})(t0);
  }
  btns.forEach(function(b){b.addEventListener('click',function(){auto=false;clearTimeout(timer);show(+b.getAttribute('data-i'),true);});});
  function play(i){if(!auto)return;show(i,true);if(i<stops.length-1)timer=setTimeout(function(){play(i+1);},1700);}
  size();window.addEventListener('resize',size);
  if(window.matchMedia){var mq=matchMedia('(prefers-color-scheme: dark)');if(mq.addEventListener)mq.addEventListener('change',function(){draw(cur);});}
  if(!reduce){
    var go=function(){timer=setTimeout(function(){play(1);},800);};
    if('IntersectionObserver' in window){var io=new IntersectionObserver(function(es){if(es[0].isIntersecting){io.disconnect();go();}},{threshold:.5});io.observe(cv);}else go();
  }
})();
"""


def e(x) -> str:
    return html.escape(str(x))


def _day(ts: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, timezone.utc).strftime("%-d %b %Y")


LIFE_AGES = ((0.0, "At launch"), (1 / 24, "1 hour"), (0.25, "6 hours"), (1.0, "1 day"), (3.0, "3 days"), (7.0, "7 days"), (30.0, "30 days"))
HERO_AGES = {0.0: "ever reach {floor} of real liquidity.", 1 / 24: "are still alive an hour after launch.", 1.0: "are still alive a day after launch.",
             7.0: "are still alive a week after launch.", 30.0: "are still alive 30 days after launch."}
CAUSE_VERBS = {SILENT: "ended when trading stopped", SOLD: "were sold down", PULLED: "had their liquidity pulled", UNOBSERVED: "lost their liquidity for a reason not seen"}


def per10k(x: float) -> str:
    """A share as launches per 10,000: whole numbers from 10 up, one decimal below."""
    v = x * 10_000
    if v <= 0:
        return "0"
    return f"{v:,.0f}" if v >= 9.95 else f"{v:.1f}"


def alive_at(g: dict, days: float) -> dict | None:
    """The Kaplan-Meier share alive at an age, with its 95% interval; None when nobody was followed that long.

    7 and 30 days use the published estimate; other ages read the step of the stored curve at that age.
    """
    key = {7.0: "7", 30.0: "30"}.get(days)
    if key:
        s = g["survival"][key]
        if not s.get("observable"):
            return None
        return {"s": s["survival"], "lo": max(s["ci_low"], 0.0), "hi": s["ci_high"], "none": bool(s.get("every_token_ended_before"))}
    curve = g.get("curve") or []
    if not curve or days > (g.get("max_followup_days") or 0.0) + 1e-9:
        return None
    pt = None
    for p in curve:
        if p[0] > days + 1e-12:
            break
        pt = p
    if pt is None:
        return None
    return {"s": pt[1], "lo": max(pt[2], 0.0), "hi": pt[3], "none": False}


def _hero(results: dict) -> str:
    """The field of 10,000 launches: how many are alive at each age, read from the curve of every launch."""
    chain = chain_block(results)
    src = chain if chain is not None else results
    cell = src["cells"][src["headline_cell"]]
    g, floor = cell["all"], f"${int(cell['settings']['floor_usd']):,}"
    stops = []
    for days, label in LIFE_AGES:
        if days not in HERO_AGES:
            continue
        a = alive_at(g, days)
        if a is None:
            continue
        v = a["s"] * 10_000
        n = int(round(v))
        shown = f"{n:,}" if n >= 1 or v == 0 else "<1"
        if a["none"]:
            note = f"None of the {g['n']:,} launches sampled was still alive. 95% bound: at most {per10k(a['hi'])} in 10,000."
        else:
            note = f"95% interval: {per10k(a['lo'])} to {per10k(a['hi'])} in 10,000."
        stops.append({"label": label, "n": n, "shown": shown, "says": HERO_AGES[days].format(floor=floor), "note": note})
    if len(stops) < 2 or alive_at(g, 0.0) is None:
        return ""
    held = stops[0]["n"]
    for s in stops:
        s["n"] = min(s["n"], held)
        s["aria"] = f"10,000 squares, one per launch: {held:,} were ever alive; {s['shown']} {s['says'].rstrip('.')}"
    if chain is not None:
        pop = "pump.fun launches"
        launches = ((src.get("audit") or {}).get("chain_listing") or {}).get("launches")
        whence = f" drawn at random from the {launches:,} pump.fun launches counted on Solana" if launches else ""
    else:
        pop, whence = "launches that traded at least once", " listed by CoinGecko"
    source = f"Estimated from {g['n']:,} launches{whence}, {_span(*src['meta']['launch_window_utc'])}. Alive means at least {floor} of real liquidity in the token's pools and a trade in the last {cell['settings']['silence_h']} hours."
    causes = ""
    for h in ("30", "7"):
        inc = {c: (g["incidence_exact"].get(c) or {}).get(h) for c in CAUSE_VERBS}
        never = (g["incidence_exact"].get(NEVER) or {}).get(h)
        if never is None or any(v is None for v in inc.values()) or never >= 1:
            continue
        ever = 1 - never
        parts = [f"{pct(v / ever, 0 if v / ever >= 0.01 else None)} {CAUSE_VERBS[c]}" for c, v in sorted(inc.items(), key=lambda kv: -kv[1]) if v > 0]
        if inc[PULLED] == 0:
            parts.append("none had their liquidity pulled")
        if parts:
            causes = f'<p class="causes">Of those ever alive, by day {h}: ' + ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1] + ".</p>"
        break
    buttons = "".join(
        f'<button type="button" data-i="{i}" aria-pressed="{"true" if i == 0 else "false"}"><span>{e(s["label"])}</span><b>{e(s["shown"])}</b></button>'
        for i, s in enumerate(stops)
    )
    data = json.dumps({"held": held, "stops": stops}).replace("</", "<\\/")
    return f"""<div class="hero sheet" id="field">
<div class="hero-text">
<p class="hero-pop">Out of every 10,000 {e(pop)}</p>
<p class="hero-num" data-num>{e(stops[0]['shown'])}</p>
<p class="hero-says" data-says>{e(stops[0]['says'])}</p>
<div class="stops" role="group" aria-label="Time since launch">{buttons}</div>
<p class="hero-note" data-note>{e(stops[0]['note'])}</p>
<p class="hero-src">{e(source)}</p>
</div>
<figure class="field"><canvas width="480" height="480" role="img" aria-label="{e(stops[0]['aria'])}"></canvas>
<ul class="key"><li><i class="k-alive"></i>Alive</li><li><i class="k-lost"></i>Was alive, then ended</li><li><i class="k-never"></i>Never reached {e(floor)}</li></ul>
{causes}</figure>
<script type="application/json" id="field-data">{data}</script>
</div>"""


CAUSE_WHY_NOT = {
    NEVER: "never held {floor} of money that could be taken out",
    SILENT: "had stopped trading by this study's count",
    SOLD: "had been sold down below the floor",
    PULLED: "had had their liquidity pulled",
    UNOBSERVED: "had lost their liquidity for a reason not seen",
    "below_the_floor_at_the_snapshot_not_yet_ended": "had fallen below {floor} in the last day before the snapshot (too recently to be counted as ended)",
}


def _times(ratio: float | None) -> str:
    if ratio is None:
        return ""
    if abs(ratio - 1.0) < 0.05:
        return "about as many"
    if abs(ratio - 0.5) < 0.025:
        return "half as many"
    return f"{ratio:.1f} times as many" if ratio < 10 else f"{ratio:,.0f} times as many"


def _gap(results: dict) -> str:
    """The first recipe anyone would reach for, beside this study's, on the same tokens at the same moment."""
    gap = results.get("obvious_recipe")
    if not gap:
        return ""
    floor, window = f"${int(gap['floor_usd']):,}", gap["silence_h"]
    groups = gap["groups"]
    a = groups["all"]

    def share(x: dict) -> str:
        return f"{per10k(x['share'])} in 10,000"

    if a["ours"]["alive"] == 0:
        verdict = f"The recipe counts {a['obvious']['alive']:,} of these tokens alive; this study counts none."
    else:
        verdict = f"The recipe counts {_times(a['ratio']['value'])}."
        lo, hi = a["ratio"]["ci95"]
        if lo is not None and hi is not None:
            verdict += f" (95% interval {lo:.1f} to {hi:.1f} times.)"
        elif lo is not None:
            none = a["ratio"].get("resamples_where_this_study_counts_none", 0)
            verdict += (f" (95% interval: at least {lo:.1f} times, with no upper bound, because in {none:,} of "
                        f"{gap.get('resamples', 0):,} resamples of the tokens this study counts none alive.)")
    why = [f"{n:,} {CAUSE_WHY_NOT[c].format(floor=floor)}" for c, n in sorted(a["obvious_alive_ours_not_alive"].items(), key=lambda kv: -kv[1]) if n and c in CAUSE_WHY_NOT]
    only = sum(a["obvious_alive_ours_not_alive"].values())
    detail = ""
    if only:
        detail += f" Of the {only:,} tokens only the recipe counts alive, " + ", ".join(why[:-1]) + (" and " if len(why) > 1 else "") + why[-1] + "."
    if a["ours_alive_obvious_dead"]:
        detail += (f" The recipe misses {a['ours_alive_obvious_dead']:,} that this study counts alive: their last trade, as the API reports it, "
                   f"is more than {window} hours old, or the reserve it reports is below the floor, while their trade rows and balances say otherwise.")
    rows = []
    names = [n for n in groups if n != "all"]
    for name in [*names, "all"]:
        g = groups[name]
        ratio = g["ratio"]["value"]
        rows.append(
            f'<tr{" class=total" if name == "all" else ""}><td>{e("All launchpads together" if name == "all" else display_name(name))}</td><td>{g["tokens"]:,}</td>'
            f'<td><b>{per10k(g["obvious"]["share"])}</b><small>{per10k(g["obvious"]["ci95"][0])} to {per10k(g["obvious"]["ci95"][1])}</small></td>'
            f'<td><b>{per10k(g["ours"]["share"])}</b><small>{per10k(g["ours"]["ci95"][0])} to {per10k(g["ours"]["ci95"][1])}</small></td>'
            f'<td><b>{per10k(abs(g["difference"]["share"]))}{" more" if g["difference"]["share"] > 0 else " fewer" if g["difference"]["share"] < 0 else ""}</b>'
            f'<small>{g["difference"]["ci95"][0] * 10_000:+,.1f} to {g["difference"]["ci95"][1] * 10_000:+,.1f}</small></td>'
            f'<td>{e(_times(ratio)) if ratio is not None else "neither counts any" if g["obvious"]["alive"] == 0 else "this study counts none"}</td></tr>'
        )
    lag, stale = gap.get("status_read_after_snapshot_min"), gap.get("status_read_before_snapshot") or 0
    when = ""
    if lag:
        apart = "less than a minute after it." if lag["max"] < 1 else f"{lag['min']:,.0f} to {lag['max']:,.0f} minutes after it (median {lag['median']:,.0f})."
        when = f" This study's count is taken at the snapshot; the recipe is read from the API's status for each token, fetched {apart}"
        if stale:
            when += f" For {stale:,} tokens the last status stored is older than the snapshot, and the recipe is judged at the snapshot."
    if gap.get("no_reported_reserve"):
        when += f" For {gap['no_reported_reserve']:,} tokens the status reports no reserve at all; the recipe counts them as not alive."
    table = (
        '<div class="scroll"><table class="life"><thead><tr><th>Launchpad</th><th>Tokens</th>'
        f'<th>The obvious recipe<small>alive today per 10,000</small></th><th>This study<small>alive at the same moment per 10,000</small></th>'
        '<th>Difference<small>per 10,000, 95% interval</small></th><th>The recipe counts</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )
    return (
        '<section id="gap"><h2>Against the obvious recipe</h2>'
        f"<p>The first recipe anyone would reach for: call a token alive today when the total pool reserve CoinGecko reports for it is at least {floor} and it traded in the last {window} hours. "
        f"On the tokens analysed here that gives <b>{share(a['obvious'])}</b> alive. This study counts only the money that could actually be taken out of the pools "
        f"(the quote side, no virtual reserves) and only trades the API has not flagged, and on the same tokens at the same moment finds <b>{share(a['ours'])}</b>. {e(verdict)}{e(detail)}</p>"
        f"{table}"
        f'<p class="note">Same tokens, weighted like every other figure on this page.{when} The interval of each share is Wilson\'s on the effective number of tokens; '
        f"that of the difference and of the ratio comes from resampling the tokens {gap['resamples']:,} times, the same tokens for both recipes. "
        "The recipe is a count of what is alive today among launches of every age; the life table above answers a different question, how many are alive at a given age.</p></section>"
    )


def _life_table(results: dict, ages: tuple = LIFE_AGES) -> str:
    """Alive per 10,000 launches at each age, launchpad by launchpad: the life table itself."""
    head = results["cells"][results["headline_cell"]]
    listed = results["meta"].get("cohort") == "listed"
    if listed:
        pads = ordered_launchpads(head)
        groups = [(display_name(p), head["launchpads"][p]) for p in pads] + ([("All launchpads together", head["all"])] if len(pads) > 1 else [])
        ages = tuple(a for a in ages if a[0] <= 7.0)              # 30 days is never answered for the pool list (Limits)
    else:
        groups = [("Every pump.fun launch", head["all"])]
    rows = []
    for name, g in groups:
        tds = [f"<td>{e(name)}</td><td>{g['n']:,}</td>"]
        for days, label in ages:
            a = alive_at(g, days)
            if a is None:
                tds.append('<td class="nyet">not yet</td>')
                continue
            if a["none"]:
                tip = f"{name}, {label.lower()}: none of the launches followed was alive; 95% bound at most {per10k(a['hi'])} in 10,000"
            else:
                tip = f"{name}, {label.lower()}: {per10k(a['s'])} in 10,000 ({pct(a['s'])}); 95% interval {per10k(a['lo'])} to {per10k(a['hi'])}"
            tds.append(f'<td tabindex="0" data-tip="{e(tip)}">{per10k(a["s"])}<span class="sr">; 95% interval {per10k(a["lo"])} to {per10k(a["hi"])}</span></td>')
        if listed:
            tds.append(f"<td>{g.get('max_followup_days') or 0:.1f} days</td>")
        rows.append(f'<tr{" class=total" if name == "All launchpads together" else ""}>' + "".join(tds) + "</tr>")
    heads = "".join(f"<th>{e(label)}</th>" for _, label in ages)
    last = '<th rowspan="2">Longest followed</th>' if listed else ""
    return (
        f'<div class="scroll"><table class="life"><thead><tr><th rowspan="2">Launchpad</th><th rowspan="2">Launches</th><th colspan="{len(ages)}" class="span">Alive per 10,000 launches, by time since launch</th>{last}</tr>'
        f'<tr>{heads}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


def _ci(s: dict) -> str:
    if not s.get("observable"):
        return "<td>not followed this long yet</td>"
    if s.get("every_token_ended_before"):
        return f"<td><b>none</b><small>every token sampled had ended; 95% bound: at most {pct(s['ci_high'])}</small></td>"
    return f"<td><b>{pct(s['survival'])}</b><small>{pct(s['ci_low'])} to {pct(s['ci_high'])}, {s['at_risk']:,} followed further</small></td>"


def _numbers_table(results: dict) -> str:
    head = results["cells"][results["headline_cell"]]
    order = (NEVER, SOLD, PULLED, UNOBSERVED, SILENT)
    thirty = results["meta"].get("cohort") != "listed"          # 30 days is never answered for the pool list (Limits)
    alive, causes = [], []
    pads = ordered_launchpads(head)
    for pad in pads + (["__all__"] if len(pads) > 1 else []):
        g = head["all"] if pad == "__all__" else head["launchpads"][pad]
        name = "All launchpads together" if pad == "__all__" else display_name(pad)
        alive.append(f"<tr><td>{e(name)}</td><td>{g['n']:,}</td>{_ci(g['survival']['7'])}{_ci(g['survival']['30']) if thirty else ''}</tr>")
        cells = []
        for c in order:
            v7, v30 = g["incidence_exact"][c]["7"], g["incidence_exact"][c]["30"]
            later = (f"<small>{pct(v30)} by day 30</small>" if v30 is not None else "<small>day 30 not reached</small>") if thirty else ""
            cells.append(f"<td>{pct(v7) if v7 is not None else 'not yet'}{later}</td>")
        causes.append(f"<tr><td>{e(name)}</td>{''.join(cells)}</tr>")
    cause_heads = "".join(f"<th>{e(CAUSE_NAMES[c])}<small>by day 7</small></th>" for c in order)
    return (
        '<div class="scroll"><table><thead><tr><th>Launchpad</th><th>Tokens</th><th>Alive after 7 days<small>95% interval</small></th>'
        + ('<th>Alive after 30 days<small>95% interval</small></th>' if thirty else '')
        + f'</tr></thead><tbody>{"".join(alive)}</tbody></table></div>'
        "<h4>How the rest ended</h4>"
        f'<div class="scroll"><table><thead><tr><th>Launchpad</th>{cause_heads}</tr></thead><tbody>{"".join(causes)}</tbody></table></div>'
    )


def _cohort_note(results: dict) -> str:
    meta, a = results["meta"], results.get("audit") or {}
    span = _span(*meta["launch_window_utc"])
    if meta.get("cohort") == "created":
        c = a.get("chain_listing") or {}
        return (
            f"Launched {e(span)}. {c.get('launches', 0):,} launches were counted on Solana over {len(c.get('days', []))} whole days; "
            f"{meta['plan']['chain_per_day']:,} a day were drawn at random and {meta['tokens']:,} analysed."
        )
    pooled = ": " + ", ".join(e(display_name(p)) for p in meta["pooled_as_other"]) if meta["pooled_as_other"] else " (none were)"
    return f"Launched {e(span)}. Launchpads with fewer than {meta['min_tokens_for_own_curve']} tokens are pooled{pooled}."


def _two_lists(results: dict) -> str:
    x = results.get("two_launch_lists")
    if not x or not x.get("pool_list") or not x.get("chain_list_traded_at_least_once"):
        return ""

    def cell(d: dict) -> str:
        s = d["7"]
        if not s.get("observable"):
            return f"<td>{d['n']:,}</td><td>not followed this long yet</td>"
        return f"<td>{d['n']:,}</td><td><b>{pct(s['alive'])}</b><small>{pct(s['ci95'][0])} to {pct(s['ci95'][1])}</small></td>"

    share = x.get("share_of_chain_launches_with_a_trade_row")
    rows = (
        f"<tr><td>CoinGecko's pool list</td>{cell(x['pool_list'])}</tr>"
        f"<tr><td>Solana, launches with at least one trade</td>{cell(x['chain_list_traded_at_least_once'])}</tr>"
        f"<tr><td>Solana, every launch</td>{cell(x['chain_list_every_launch'])}</tr>"
    )
    return (
        "<h3>pump.fun from the two launch lists</h3>"
        f"<p>The pool list only carries launches that have traded. Over the launch days both lists cover ({e(x['launches_from_utc'][:10])} to {e(x['launches_to_utc'][:10])}), "
        + (f"{pct(share)} of pump.fun launches counted on Solana have at least one trade row. " if share is not None else "")
        + "If the two lists describe the same tokens, the first two rows should agree.</p>"
        f'<div class="scroll"><table><thead><tr><th>Launch list</th><th>Tokens</th><th>Alive after 7 days<small>95% interval</small></th></tr></thead><tbody>{rows}</tbody></table></div>'
    )


def _sensitivity(results: dict) -> str:
    cells, head_key = results["cells"], results["headline_cell"]
    pads = [p for p in ordered_launchpads(cells[head_key]) if p != "other"]
    con = results["conclusion"]
    compare = "pairs" in con
    h = con.get("ordering_horizon_days", 30)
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
            later = (f"<small>{pct(s30['survival'])} at 30 d</small>" if s30.get("observable") else "<small>30 d not reached</small>") if results["meta"].get("cohort") != "listed" else ""
            tds.append(f"<td>{pct(s7['survival']) if s7.get('observable') else 'not yet'}{later}</td>")
        if compare:
            tds.append(f"<td>{' › '.join(display_name(p) for p in c[f'ordering_{h}d']) or 'n/a'}</td>")
            lr = c["logrank"]
            tds.append(f"<td>{'p < 0.001' if lr and lr['overall_p'] < 0.001 else ('p = %.3f' % lr['overall_p'] if lr else 'n/a')}</td>")
        rows.append(f'<tr{" class=head-cell" if key == head_key else ""}>' + "".join(tds) + "</tr>")
    heads = "".join(f"<th>{e(display_name(p))}<small>alive at 7 d</small></th>" for p in pads)
    extra = f"<th>Order at {h} days</th><th>Log-rank, all launchpads</th>" if compare else ""
    table = (
        f'<details class="more"><summary>Every definition tried ({len(rows)})</summary>'
        f'<div class="scroll"><table><thead><tr><th>Floor, silence window, flagged trades</th>{heads}{extra}</tr></thead><tbody>{"".join(rows)}</tbody></table></div></details>'
    )
    if not compare:
        return table
    sep = con.get("separated_pairs") or []
    if sep:
        verdict = "Pairs that differ under every definition tried: " + "; ".join(f"{display_name(a)} and {display_name(b)}" for a, b in sep) + "."
    else:
        verdict = "No pair of launchpads differs under every definition tried: the data does not separate the launchpads."
    flips = len(con.get("cells_where_ordering_differs", con.get("cells_where_30d_ordering_differs", [])))
    return (
        f"<p>{e(verdict)} The ranking at {h} days differs from the headline ranking in {flips} of {con['cells_checked']} definitions. "
        f"Two launchpads are called different only if their curves differ significantly (log-rank, Holm-corrected, 0.05) and their order at {h} days never flips.</p>"
        + table
    )


def _audit(results: dict) -> str:
    a = results.get("audit") or {}
    head = results["cells"][results["headline_cell"]]["all"]
    created = results["meta"].get("cohort") == "created"
    items = []
    if a.get("sampled_tokens") is not None:
        ex = a.get("excluded") or {}
        where = "counted on Solana" if created else "listed in the launch window"
        items.append(
            f"{a['cohort_tokens']:,} launches were {where}, {a['sampled_tokens']:,} were drawn for analysis and {a['analysed_tokens']:,} were analysed. "
            + ("None was left out." if not ex else "Left out: " + "; ".join(f"{n:,} ({e(r)})" for r, n in ex.items()) + ".")
        )
    low = a.get("if_left_out_never_alive")
    if low:
        items.append("If every launch left out is taken as never having reached the floor, the shares alive become " + " and ".join(f"{pct(v)} at {h} days" for h, v in low.items()) + ".")
    c = a.get("chain_listing")
    if c:
        short = [d for d in c.get("days", []) if d["resolved"] < d["sampled"]]
        items.append(
            f"{c.get('failed_transactions', 0):,} failed transactions signed by the mint authority were not counted as launches. "
            + ("Every sampled creation transaction was read back." if not short and not c.get("problems") else "Not read back: " + "; ".join(f"{n:,} ({e(k)})" for k, n in (c.get("problems") or {}).items()) + ".")
        )
    cov = a.get("listing_coverage")
    if cov:
        shares = {k: v["share"] for k, v in cov.items() if v.get("share") is not None}
        if shares:
            worst = min(shares, key=shares.get)
            items.append(
                f"The pool list was recorded in time for {pct(sum(shares.values()) / len(shares), 0)} of the launch window on average over {len(shares)} launchpads "
                f"(lowest: {e(display_name(worst))}, {pct(shares[worst], 0)}). Launches in a stretch that was not recorded in time are in no figure."
            )
    q = a.get("launch_pool_quote_assets")
    if q:
        items.append(f"{q['not_counted_tokens']:,} tokens launched against an asset that is not counted as real liquidity (another launchpad coin, for example). They can only ever show as never reaching the floor.")
    st = a.get("stream")
    if st:
        shares = {p: x for p, x in st["by_launchpad"].items() if x.get("share_traded") is not None}
        text = (
            f"CoinGecko's new-token stream announced {st['announced']:,} launches from {e(st['first_utc'][:16].replace('T', ' '))} to {e(st['last_utc'][:16].replace('T', ' '))} UTC "
            f"({st['connected_hours']:.0f} hours connected). The pool list carries only launches that traded, so the share of announced launches it carried is the share that traded at all"
        )
        if shares:
            text += ": " + "; ".join(f"{e(display_name(p))} {pct(x['share_traded'])} of {x['announced']:,}" for p, x in shares.items()) + "."
        else:
            text += ". Too few launches have had their pool list recorded yet to give a share."
        low = st.get("alive_7d_counting_launches_that_never_traded") or {}
        if low:
            text += (
                " Counting launches that never traded as never alive, the share alive at 7 days becomes "
                + "; ".join(f"{e(display_name(p))} {pct(v)}" for p, v in low.items())
                + ". That assumes the share that traded was the same for the launches in the figure, which are older than the ones the stream saw."
            )
        pv = st.get("pump_fun_announced_vs_chain")
        if pv:
            text += f" Over {pv['hours']:.0f} connected hours the stream announced {pv['announced']:,} pump.fun launches and Solana shows {pv['on_chain']:,} ({pct(pv['share'])})."
        items.append(text)
    b = a.get("balances")
    if b:
        items.append(
            f"Liquidity is rebuilt from trade and liquidity rows, then squared with the balance CoinGecko reports for each pool. "
            f"{a.get('migrated_tokens', 0):,} tokens moved from their curve to a DEX pool; the move has no row, so the curve's balance is carried over. "
            f"{b['tokens_with_an_opening_balance_found_from_rows']:,} tokens had a pool that paid out over $100 more than its rows ever brought in: it was opened with a deposit that has no row, entered at the pool's first row. "
            f"For {b['tokens_with_an_opening_balance_found_from_the_reported_balance']:,} tokens a reported balance was $100 or more above the rows (entered the same way), "
            f"for {b['tokens_with_fees_taken_off']:,} it was below them on a curve or a pool with liquidity rows (fees, taken off across the trades), "
            f"and for {b['tokens_with_an_unseen_withdrawal']:,} it was below them on a DEX with no liquidity rows (a withdrawal, dated as late as the rows allow). "
            f"{b['tokens_with_a_pool_that_had_no_reported_balance']:,} tokens had a pool with no reported balance."
        )
        shares = b.get("curve_fee_share_of_volume") or {}
        if shares:
            items.append(
                "Trade rows carry what the trader paid, fees included. Fees found on curves still in use, as a share of traded volume (median): "
                + "; ".join(f"{e(display_name(pad))} {pct(x['median'], 2)} ({x['curves']:,} curves)" for pad, x in shares.items()) + "."
            )
    g = a.get("gap_to_reported_balance_usd") or {}
    if g.get("tokens_compared"):
        items.append(f"Before that squaring, rows alone against the reported balances over {g['tokens_compared']:,} tokens: median gap ${g['median']:,.0f}, 90th percentile ${g['p90']:,.0f}, {pct(g['share_over_500'])} of tokens off by more than $500.")
    alone = (results.get("variants") or {}).get("rows_only")
    if alone:
        am = (results.get("variants") or {}).get("rows_only_meta") or {}
        items.append(
            "From rows alone, with nothing squared against reported balances: "
            + "; ".join(f"{e(display_name(p))} {pct(x['7']) if x.get('7') is not None else 'n/a'} alive at 7 days" for p, x in alone.items())
            + f". The outcome of {am.get('tokens_with_a_different_outcome', 0):,} of {am.get('tokens_compared', 0):,} tokens differs from the headline."
        )
    lt = a.get("last_trade_field")
    if lt and lt.get("tokens_checked"):
        how = (
            "Every token's trades were asked for right up to the snapshot."
            if lt["full_history_round"]
            else "In this round a token still on its launch pool was cut an hour after its reported last trade; one token in twenty was asked for right up to the snapshot as a control."
        )
        items.append(
            f"{how} Of {lt['tokens_checked']:,} {'tokens' if lt['full_history_round'] else 'control tokens'} still on their launch pool, "
            f"{lt['of_those_with_a_trade_row_after_it']:,} had a trade after the last trade CoinGecko reports for the token. "
            f"The {lt['tokens_that_left_their_launch_pool']:,} tokens that had left their launch pool are always asked for in full, because that field stops at the launch pool: "
            f"{lt['of_those_with_a_trade_after_the_reported_last']:,} of them traded after it. "
            f"Of {lt['tokens_with_no_reported_trade']:,} tokens with no reported trade, {lt['of_those_with_trade_rows']:,} had trade rows."
        )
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
    rows, tally = [], {}
    for key in sorted(TITLES):
        c = reg.get(key) or {"title": TITLES[key], "status": "not_run", "result": "Not run yet.", "updated_utc": ""}
        icon, word = STATUS_WORDS[c["status"]]
        tally[c["status"]] = tally.get(c["status"], 0) + 1
        ev = f' <a href="{e(c["evidence"])}">Evidence</a>' if c.get("evidence") else ""
        rows.append(
            f'<li><span class="id">{key}</span><div><div class="what">{e(c["title"])}</div><div class="res">{e(c["result"])}{ev}</div></div>'
            f'<div class="st st-{e(c["status"])}">{icon} {word}<span>{e(c.get("updated_utc", "")[:10])}</span></div></li>'
        )
    words = {"passed": "passed", "failed": "failed", "running": "running", "pending": "waiting for their date", "not_run": "not run yet"}
    summary = ", ".join(f"{n} {words[k]}" for k in STATUS_WORDS if (n := tally.get(k)))
    return f'<p class="tally">{len(rows)} checks: {e(summary)}.</p><ol class="register">{"".join(rows)}</ol>'


def _history(history: list[dict]) -> str:
    if not history:
        return "<p>No runs recorded yet.</p>"
    pads = sorted({p for h in history for p in h.get("alive_7d", {})})
    chain = any(h.get("pump_fun_all_launches") for h in history)
    head = "".join(f"<th>{e(display_name(p))}<small>alive at 7 d</small></th>" for p in pads)
    if chain:
        head += "<th>Every pump.fun launch<small>alive at 7 d, at 30 d</small></th>"

    def chain_cell(h: dict) -> str:
        c = h.get("pump_fun_all_launches") or {}
        seven, thirty = c.get("alive_7d"), c.get("alive_30d")
        return f"<td>{pct(seven) if seven is not None else 'n/a'}<small>{pct(thirty) if thirty is not None else 'n/a'}</small></td>"

    rows = "".join(
        f"<tr><td>{e(h['snapshot_utc'][:16].replace('T', ' '))} UTC</td><td>{h['tokens']:,}</td>"
        + "".join(f"<td>{pct(h['alive_7d'][p]) if h['alive_7d'].get(p) is not None else 'n/a'}</td>" for p in pads)
        + (chain_cell(h) if chain else "")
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

LAST_ROUND = "2026-12-15"       # the final round of data (METHODS.md, Amendments 11 and 12); nothing is fetched after it


def _rounds(meta: dict) -> str:
    """What the reader should know about when the data stops."""
    if meta.get("simulated"):
        return ""
    if meta["snapshot_utc"][:10] >= LAST_ROUND:
        return ("The last round of data was pulled on 15 December 2026, and it was not a full one: tokens still on their launch pool "
                "that never held $1,000 were asked for their trades only up to an hour after their reported last trade (Methods, Amendments 11 and 12). "
                "Nothing is fetched after it; the daily job only rebuilds and re-checks these numbers.")
    return ("The last round of data is pulled on 15 December 2026. Until then the numbers are those of the snapshot above, "
            "rebuilt and re-checked each day; nothing is fetched after that round.")


LIMITS = """
<ul>
<li>For launchpads other than pump.fun, 30 days is not answered. CoinGecko's pool list drops a pool about a week after its last trade, so launches older than that cannot be listed, and the ones still listed are the ones that kept trading.</li>
<li>The comparison across launchpads covers launches that had traded at least once when the list was recorded. A launch nobody ever traded is in the pump.fun count from Solana and in no other row.</li>
<li>pump.fun's launch list is read from Solana: the transactions its mint authority signed. Every outcome comes from the CoinGecko API. A launch CoinGecko has no record of is left out, and counted above.</li>
<li>Deposits and withdrawals are in the data only for PumpSwap and Meteora DAMM v2, and only from May 2026. Elsewhere a withdrawal can be detected from the balance reported today, but not dated; it is dated as late as the trade rows allow, which can only lengthen a token's recorded life.</li>
<li>A token paired with another launchpad coin holds no real liquidity under these definitions, whatever its price says.</li>
<li>A token that drops out and comes back is counted as alive in between. The section above says how many did.</li>
<li>One curve per launchpad pools tokens launched on different days. If the odds of dying shifted during the launch window, the curve averages over that.</li>
<li>A launch's time is the creation time CoinGecko gives its first launchpad pool. For an old pool that starts trading again, that can be when CoinGecko first saw it trade, not when it was made, so an old token can enter the comparison as a new launch. Check (b) below compares the two on Solana and lists every case it found.</li>
<li>Tokens that reach the floor only after the snapshot are recorded as never having reached it. No round of data follows the last one, so this is not corrected later.</li>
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
        chain = chain_block(results)
        second = chain if chain is not None and chain is not results else None
        first_title = {"listed": "Launchpads side by side: launches that had traded at least once", "created": "Every pump.fun launch, counted on Solana"}.get(meta.get("cohort"), "By launchpad")
        numbers = f"<h3>{e(first_title)}</h3>{_numbers_table(results)}<p class=\"note\">{_cohort_note(results)}</p>"
        sens = _sensitivity(results)
        if second is not None:
            numbers += f"<h3>Every pump.fun launch, counted on Solana</h3>{_numbers_table(second)}<p class=\"note\">{_cohort_note(second)}</p>" + _two_lists(results)
            sens += "<h3>Every pump.fun launch</h3>" + _sensitivity(second)
        body = f"""
<section id="numbers"><h2>The numbers</h2>
<p>Each share is a Kaplan-Meier estimate with its 95% interval and the number of tokens followed beyond that day. The cause columns are cumulative incidence: the share of all launches that had ended that way by day 7 and by day 30.</p>
{numbers}
</section>
<section><h2>What counts as alive</h2>{defs}<p>These definitions, the tests and the rule for calling two launchpads different were <a href="{e(methods_url)}">written down and committed</a> before any outcome data was pulled. Later changes are listed there with their dates and reasons.</p></section>
<section><h2>Under other definitions</h2>{sens}</section>
"""
        hero = _hero(results)
        gap = _gap(results)
        listed = meta.get("cohort") == "listed"
        life_intro = (
            f"Of every 10,000 launches that traded at least once, launched {e(_span(*meta['launch_window_utc']))}, how many were still alive at each age. "
            if listed else f"Of every 10,000 pump.fun launches, launched {e(_span(*meta['launch_window_utc']))}, how many were still alive at each age. "
        )
        life_note = (
            "“Not yet” means no launch in that row has been followed that long. "
            "Hover over or focus a number for its 95% interval. " + ("30 days cannot be answered for these launches (see Limits)." if listed else "")
        )
        life = (
            f'<section id="life"><h2>Launchpad by launchpad</h2><p>{life_intro}Each number is read off the Kaplan-Meier curve of its row.</p>{_life_table(results)}<p class="note">{life_note}</p>'
            + (f"<h3>Every pump.fun launch, counted on Solana</h3>{_life_table(second)}" if second is not None else "")
            + "</section>"
            + '<section class="fig-head"><h2>Alive after 7 and 30 days</h2><p>The question this page was built to answer. The definitions, the tests and the rule for calling two launchpads different were fixed before any outcome data was pulled.</p></section>'
        )
        audit_body = _audit(results) if second is None else f"<h3>{e(first_title)}</h3>{_audit(results)}<h3>Every pump.fun launch, counted on Solana</h3>{_audit(second)}"
        audit = f'<section><h2>What did not reconcile</h2>{audit_body}</section>'
        description = title
    else:
        stamp, sim, hero, life, gap = "No result yet", "", "", "", ""
        figure = (
            '<div class="sheet empty"><h2>No result yet</h2>'
            "<p>The definitions, the tests and the sampling plan are fixed and committed, and the launch lists are being recorded. "
            "No token's outcome has been analysed yet. The first numbers appear here when the first pull has finished.</p>"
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
<p class="lede">A life table for tokens: the share of Solana launchpad tokens that still holds real liquidity a week after launch, launchpad by launchpad, the same for every pump.fun launch after 30 days, and what ended the rest.</p>
{hero}
{life}
{figure}
{gap}
{body}
<section><h2>Checks</h2>
<p>None of these is marked by the people who built this. Each compares the result with something outside it, and a check that fails is listed as failed.</p>
{_register(register)}</section>
{audit}
<section><h2>Limits</h2>{LIMITS}{f'<p class="note">{e(_rounds(results["meta"]))}</p>' if results and _rounds(results["meta"]) else ""}</section>
<section><h2>Rebuild it</h2>
<p>Every API response is stored unchanged with its SHA-256 hash, and the list of hashes is in the repository. The responses themselves are not published: CoinGecko's API terms do not allow that. Each day a scheduled job builds the token tables from them, one row per token with its launch time, whether and when it ended, and why. On a clean machine with no key and no stored responses, a second job rebuilds every number on this page from those tables and fails if any differs from the published file.</p>
{_history(history)}
<p>{repo_link}</p></section>
<footer><b>Data by CoinGecko API</b><span>pump.fun's launch list is read from Solana. The checks also use a block explorer and Dune. No outcome comes from any of them.</span></footer>
</div><div id="tip" role="tooltip"></div><script>{JS}</script></body></html>
"""


def copy_evidence(register: dict, out_dir: str | Path) -> None:
    """Put each check's evidence file next to the page, so its relative "Evidence" link opens.

    Only files under checks/ (relative to the working directory, the checkout) are copied; links are left as they are.
    """
    out = Path(out_dir)
    for check in register.values():
        ev = check.get("evidence") if isinstance(check, dict) else None
        if not ev or "://" in ev:
            continue
        rel = Path(ev)
        if rel.is_absolute() or rel.parts[:1] != ("checks",) or ".." in rel.parts or not rel.is_file():
            continue
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(rel.read_bytes())


def write_site(out_dir: str | Path, results_path: str | Path = "results/results.json", register_path: str | Path = "checks/register.json", history_path: str | Path = "results/history.jsonl", repo_url: str | None = None) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    results = json.loads(Path(results_path).read_text()) if Path(results_path).exists() else None
    register = json.loads(Path(register_path).read_text()) if Path(register_path).exists() else {}
    history = [json.loads(line) for line in Path(history_path).read_text().splitlines()] if Path(history_path).exists() else []
    (out / "index.html").write_text(build_page(results, register, history, repo_url=repo_url))
    copy_evidence(register, out)
    if results:
        (out / "figure.svg").write_text(build_svg(results))
        (out / "results.json").write_text(json.dumps(results, sort_keys=True))
    (out / ".nojekyll").write_text("")
    return out / "index.html"
