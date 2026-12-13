"""Build, write and compare the published results file."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import analysis, pipeline
from .adapters import load_committed_quote_assets, load_quote_assets

RESULTS = "results/results.json"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit_summary(diag: dict, quotes: dict) -> dict:
    """What the build could not reconcile, in numbers. Published as is."""
    d: pd.DataFrame = diag["tokens"]
    out = {k: diag[k] for k in ("cohort_tokens", "sampled_tokens", "analysed_tokens", "excluded", "cohort_by_launchpad", "sample_by_launchpad", "strata")}
    for k in ("cohort", "listing_coverage", "chain_listing"):
        if diag.get(k) is not None:
            out[k] = diag[k]
    if diag.get("weight_sampled"):
        # the share of launches (by weight) that the analysed tokens stand for
        out["analysed_share_of_launches"] = diag["weight_analysed"] / diag["weight_sampled"]
    if d.empty:
        return out
    gap = d["gap_to_reported_usd"].dropna().abs()       # rows, carried units and opening balances alone against the reported balances
    both = d.dropna(subset=["last_trade_reported", "last_trade_in_rows"])
    out.update(
        {
            "trade_rows": int(d["trades"].sum()),
            "liquidity_event_rows": int(d["lp_events"].sum()),
            "tokens_with_no_trade_rows": int((d["trades"] == 0).sum()),
            "launch_pool_quote_assets": {
                "counted": {quotes.get(q, q): int(n) for q, n in d[d["quote_counts"]]["quote"].value_counts().items()},
                "not_counted_tokens": int((~d["quote_counts"]).sum()),
                "not_counted_top": {q: int(n) for q, n in d[~d["quote_counts"]]["quote"].value_counts().head(8).items()},
            },
            "migrated_tokens": int(d["migrated"].sum()),
            "tokens_with_pools_lacking_liquidity_rows": int(d["lp_unobservable"].sum()),
            "gap_to_reported_balance_usd": {
                "tokens_compared": int(len(gap)),
                "median": float(gap.median()) if len(gap) else None,
                "p90": float(gap.quantile(0.9)) if len(gap) else None,
                "p99": float(gap.quantile(0.99)) if len(gap) else None,
                "share_over_500": float((gap > 500).mean()) if len(gap) else None,
            },
            "last_trade_time_rows_vs_status": {
                "tokens_compared": int(len(both)),
                "share_within_60s": float(((both["last_trade_reported"] - both["last_trade_in_rows"]).abs() <= 60).mean()) if len(both) else None,
            },
        }
    )
    if "fees_usd" in d:
        # What was squared with the balances the API reports for each pool (METHODS amendment 7).
        fee = d.dropna(subset=["curve_fee_share"])
        fee = fee[fee["curve_volume_usd"] > 500]
        out["balances"] = {
            "tokens_with_a_pool_that_had_no_reported_balance": int((d["pools_without_reported_balance"] > 0).sum()),
            "tokens_with_an_opening_balance_found_from_rows": int(((d["unseen_inflow_usd"] - d["opening_from_reported_usd"]) > 100).sum()),
            "tokens_with_an_opening_balance_found_from_the_reported_balance": int((d["opening_from_reported_usd"] > 0).sum()),
            "tokens_with_fees_taken_off": int((d["fees_usd"] > 0).sum()),
            "tokens_with_an_unseen_withdrawal": int((d["unseen_withdrawal_usd"] > 0).sum()),
            "tokens_whose_destination_pool_was_not_reported": int(d["destination_inferred"].sum()),
            # fees as a share of traded volume, on curves still in use with over $500 traded and a gap of $100 or more
            "curve_fee_share_of_volume": {
                pad: {"curves": int(len(g)), "median": float(g["curve_fee_share"].median()), "p10": float(g["curve_fee_share"].quantile(0.1)), "p90": float(g["curve_fee_share"].quantile(0.9))}
                for pad, g in fee.groupby("launchpad", sort=True)
            },
        }
    if "control" in d:
        # Did anything follow the reported last trade? Checked on every token whose trades were asked for
        # right up to the snapshot: all of them in a full round, the control sample otherwise.
        full_round = bool(diag.get("full_history"))
        left = d[d["left_launch_pool"]]
        on_pool = d[~d["left_launch_pool"]]
        checked = on_pool[(on_pool["control"] | full_round) & on_pool["last_trade_reported"].notna()]
        silent = on_pool[on_pool["last_trade_reported"].isna()]
        out["last_trade_field"] = {
            "full_history_round": full_round,
            "tokens_checked": int(len(checked)),
            "of_those_with_a_trade_row_after_it": int((checked["trades_after_reported_last"] > 0).sum()),
            "by_launchpad": {
                pad: {"tokens": int(len(g)), "with_a_later_trade": int((g["trades_after_reported_last"] > 0).sum())}
                for pad, g in checked.groupby("launchpad", sort=True)
            },
            "tokens_that_left_their_launch_pool": int(len(left)),
            "of_those_with_a_trade_after_the_reported_last": int((left["trades_after_reported_last"] > 0).sum()),
            "tokens_with_no_reported_trade": int(len(silent)),
            "of_those_with_trade_rows": int((silent["trades"] > 0).sum()),
        }
    return out


STREAM_MIN_LAUNCHES = 30      # below this many announced launches a launchpad's share is not published


def stream_summary(launches: pd.DataFrame, stretches: pd.DataFrame) -> dict | None:
    """What the OnchainNewToken stream announced, and how much of it the pool list carried."""
    from .audit import wilson

    if launches.empty:
        return None
    use = launches[launches["connected"]]
    out = {
        "announced": int(len(launches)),
        "announced_while_connected": int(len(use)),
        "first_utc": _iso(float(launches["t"].min())), "last_utc": _iso(float(launches["t"].max())),
        "connected_hours": float(((stretches["end"] - stretches["start"]).clip(lower=0)).sum() / 3600.0) if len(stretches) else 0.0,
        "launchpad_unknown": int(use["launchpad"].isna().sum()),
        "announced_by_launchpad": {k: int(v) for k, v in use["launchpad"].value_counts().sort_index().items()},
        "by_launchpad": {},
    }
    rec = use[use["listing_recorded"]]
    for pad, g in rec.groupby("launchpad", sort=True):
        k, n = int(g["in_pool_list"].sum()), int(len(g))
        entry = {"announced": n, "in_pool_list": k}
        if n >= STREAM_MIN_LAUNCHES:
            entry["share_traded"] = k / n
            entry["share_traded_ci95"] = list(wilson(k, n))
        out["by_launchpad"][pad] = entry
    both = stretches.dropna(subset=["pump_fun_on_chain"])
    if len(both) and both["pump_fun_on_chain"].sum() > 0:
        out["pump_fun_announced_vs_chain"] = {
            "hours": float((both["end"] - both["start"]).sum() / 3600.0),
            "announced": int(both["pump_fun_announced"].sum()),
            "on_chain": int(both["pump_fun_on_chain"].sum()),
            "share": float(both["pump_fun_announced"].sum() / both["pump_fun_on_chain"].sum()),
        }
    return out


def _alive(block: dict, h: str) -> dict:
    s = block["survival"][h]
    return {"observable": bool(s.get("observable")), "alive": s.get("survival"), "ci95": [s.get("ci_low"), s.get("ci_high")], "at_risk": s.get("at_risk")}


def _one_group(rows: pd.DataFrame) -> dict | None:
    """Headline-cell survival of one set of tokens taken together."""
    if rows.empty:
        return None
    rows = rows.sort_values("token", kind="mergesort").reset_index(drop=True)
    cell = analysis.analyse_cell(rows, pd.Series(["all"] * len(rows), index=rows.index), full=False, n_boot=0)
    return {"n": int(len(rows)), "7": _alive(cell["all"], "7"), "30": _alive(cell["all"], "30")}


def two_lists_check(listed: pd.DataFrame, created: pd.DataFrame, created_diag: pd.DataFrame, pad: str = "pump-fun") -> dict | None:
    """pump.fun at 7 days from the two launch lists, over the launch days they share (METHODS amendment 5).

    The pool list only carries launches that have traded, so the chain cohort
    is cut down to launches with at least one trade row before comparing.
    """
    a = _headline_rows(listed)
    a = a[a["launchpad"] == pad]
    b = _headline_rows(created)
    if a.empty or b.empty:
        return None
    lo, hi = max(a["t0"].min(), b["t0"].min()), min(a["t0"].max(), b["t0"].max())
    if hi <= lo:
        return None
    a, b = a[(a["t0"] >= lo) & (a["t0"] <= hi)], b[(b["t0"] >= lo) & (b["t0"] <= hi)]
    traded = set(created_diag.loc[created_diag["trades"] > 0, "token"])
    bt = b[b["token"].isin(traded)]
    return {
        "launchpad": pad,
        "launches_from_utc": _iso(lo), "launches_to_utc": _iso(hi),
        "pool_list": _one_group(a),
        "chain_list_traded_at_least_once": _one_group(bt),
        "chain_list_every_launch": _one_group(b),
        "share_of_chain_launches_with_a_trade_row": float(bt["weight"].sum() / b["weight"].sum()) if len(b) else None,
    }


def _meta(plan, quotes: dict, manifest_path) -> dict:
    return {
        "snapshot_utc": _iso(plan.snapshot),
        "cutoff_headline_utc": _iso(plan.snapshot - 86_400),
        "plan": {
            "launchpads": plan.launchpads, "windows_utc": [[_iso(a), _iso(b)] for a, b in plan.windows], "per_stratum": plan.per_stratum, "seed": plan.seed,
            "chain_windows_utc": [[_iso(a), _iso(b)] for a, b in plan.created_windows], "chain_per_day": plan.created_per_day,
        },
        "quote_assets": sorted(quotes.values()),
        "raw_manifest_sha256": hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest() if Path(manifest_path).exists() else None,
    }


COHORTS = ("listed", "created")


def build_tables(raw_root, plan, quotes: dict, committed: dict, work, out_dir) -> list[str]:
    """Step one, from the stored responses: one token table per cohort, written to `out_dir`.

    These tables are the frozen snapshot a clean machine rebuilds the results
    from. They hold one row per token and definition (launch time, whether and
    when it ended, why) and one row of bookkeeping per token; no API response.
    """
    work, out_dir = Path(work), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*"):
        old.unlink()
    done = []
    for cohort, wanted in zip(COHORTS, (bool(plan.windows), bool(plan.created_windows))):
        if not wanted:
            continue
        tokens, diag = pipeline.build(raw_root, plan, quotes, work / cohort, cohort=cohort)
        if tokens.empty:
            continue
        tokens.to_parquet(out_dir / f"{cohort}_tokens.parquet", index=False)
        diag["tokens"].to_parquet(out_dir / f"{cohort}_diagnostics.parquet", index=False)
        (out_dir / f"{cohort}_facts.json").write_text(json.dumps({k: v for k, v in diag.items() if k not in ("tokens", "rows_only")}, indent=1, sort_keys=True) + "\n")
        # Amendment 7: the headline again from rows alone, nothing squared with the reported balances.
        diag["rows_only"].to_parquet(out_dir / f"{cohort}_rows_only_headline.parquet", index=False)
        if cohort == "listed":
            launches, stretches = pipeline.stream_table(raw_root, plan)
            if not launches.empty:
                launches.to_parquet(out_dir / "stream_launches.parquet", index=False)
                stretches.to_parquet(out_dir / "stream_stretches.parquet", index=False)
        if set(committed) != set(quotes):
            # Amendment 1: the headline again, counting only the quote assets first listed.
            narrow, _ = pipeline.build(raw_root, plan, committed, work / "variant_committed_quotes" / cohort, cohort=cohort)
            _headline_rows(narrow).to_parquet(out_dir / f"{cohort}_narrow_headline.parquet", index=False)
        done.append(cohort)
    return done


OBVIOUS_RECIPE = (
    "alive today = the total pool reserve the API reports for the token (total_reserve_in_usd) is at least the floor, "
    "and its reported last trade is less than one silence window old"
)


def _share_interval(share: float, n_eff: float, z: float = 1.959964) -> list[float]:
    """Wilson interval for a weighted share, on the effective number of tokens."""
    if n_eff <= 0:
        return [None, None]
    centre = (share + z * z / (2 * n_eff)) / (1 + z * z / n_eff)
    half = z * np.sqrt(share * (1 - share) / n_eff + z * z / (4 * n_eff * n_eff)) / (1 + z * z / n_eff)
    return [max(0.0, float(centre - half)), min(1.0, float(centre + half))]


_UNBOUNDED = 1e300   # stands for an infinite ratio in the percentile, which interpolates


def obvious_recipe(head: pd.DataFrame, diag: pd.DataFrame, n_boot: int = 2000, seed: int = 20261210, snapshot: float | None = None) -> dict | None:
    """The first recipe anyone would reach for, set beside this study's on the same tokens at the same moment.

    The recipe: a token is alive today when the API's total pool reserve for it
    is at least the floor and it traded within the last silence window. Ours:
    alive at the snapshot as METHODS defines it (quote-side reserves actually
    held, no virtual reserves, a trade the API has not flagged). `head` holds
    the headline row of every analysed token, `diag` its bookkeeping row.
    Shares are weighted like every other figure; the interval of a share is
    Wilson's on the effective number of tokens, that of the difference and of
    the ratio comes from resampling tokens, the same tokens for both recipes.
    """
    need = {"reported_total_reserve_usd", "last_trade_reported", "status_at"}
    if not need <= set(diag.columns) or "alive_at_snapshot" not in head.columns:
        return None
    f, w, _ = analysis.HEADLINE
    df = head.merge(diag[["token", *sorted(need)]], on="token", how="left").sort_values("token", kind="mergesort").reset_index(drop=True)
    last = df["last_trade_reported"].to_numpy(float)
    # "today" is the moment the API was asked for the token's status. A status older than the snapshot
    # (the token was not asked about again in the last round) is judged at the snapshot.
    at = df["status_at"].to_numpy(float)
    today = at if snapshot is None else np.maximum(np.nan_to_num(at, nan=-np.inf), snapshot)
    traded = np.nan_to_num(last, nan=-np.inf) > today - w * 3600.0
    df["obvious"] = (df["reported_total_reserve_usd"].fillna(0.0).to_numpy(float) >= f) & traded
    # ours: alive at the snapshot (METHODS "Alive"), not "not yet ended", which also holds for a token that fell
    # below the floor in the last window before the snapshot (no end is counted after the cut-off)
    df["ours"] = df["alive_at_snapshot"].to_numpy(bool)
    groups, _small = analysis.assign_groups(df["launchpad"])
    df["group"] = groups.values
    rng = np.random.default_rng(seed)
    out = {}
    for name in [*sorted(df["group"].unique(), key=lambda x: (x == analysis.OTHER, x)), "all"]:
        g = df if name == "all" else df[df["group"] == name]
        wt, a, b = g["weight"].to_numpy(float), g["obvious"].to_numpy(float), g["ours"].to_numpy(float)
        n_eff = float(wt.sum() ** 2 / (wt ** 2).sum())
        pa, pb = float((wt * a).sum() / wt.sum()), float((wt * b).sum() / wt.sum())
        draws = rng.multinomial(len(g), np.full(len(g), 1.0 / len(g)), size=n_boot) * wt
        tot = draws.sum(axis=1)
        da, db = draws @ a / tot, draws @ b / tot
        with np.errstate(divide="ignore", invalid="ignore"):
            ratios = da / db
        # A resample in which this study counts none alive but the recipe counts some has no finite ratio: it is
        # unbounded, not missing; leaving it out would pull the upper end of the interval down. 0/0 has no ratio.
        unbounded = (db == 0) & (da > 0)
        ratios = np.where(unbounded, _UNBOUNDED, ratios)[np.isfinite(ratios) | unbounded]
        hi = float(np.percentile(ratios, 97.5)) if len(ratios) else None
        only_a = g[(g["obvious"]) & (~g["ours"])]
        out[name] = {
            "tokens": int(len(g)),
            "obvious": {"alive": int(a.sum()), "share": pa, "ci95": _share_interval(pa, n_eff)},
            "ours": {"alive": int(b.sum()), "share": pb, "ci95": _share_interval(pb, n_eff)},
            "difference": {"share": pa - pb, "ci95": [float(x) for x in np.percentile(da - db, [2.5, 97.5])]},
            "ratio": {
                "value": (pa / pb) if pb > 0 else None,
                # an upper end of None means no upper bound: too many resamples in which this study counts none
                "ci95": [float(np.percentile(ratios, 2.5)), hi if hi < _UNBOUNDED * 1e-20 else None] if pb > 0 and len(ratios) else [None, None],
                "resamples_with_a_ratio": int(len(ratios)),
                "resamples_where_this_study_counts_none": int(unbounded.sum()),
            },
            "both_alive": int((g["obvious"] & g["ours"]).sum()),
            "obvious_alive_ours_not_alive": {c: int(n) for c, n in only_a["cause"].where(only_a["ended"], "below_the_floor_at_the_snapshot_not_yet_ended").value_counts().sort_index().items()},
            "ours_alive_obvious_dead": int(((~g["obvious"]) & g["ours"]).sum()),
        }
    res = {"recipe": OBVIOUS_RECIPE, "floor_usd": f, "silence_h": w, "resamples": int(n_boot), "groups": out,
           # a status with no reserve in it gives the recipe nothing to count: the token is not alive by it
           "no_reported_reserve": int(df["reported_total_reserve_usd"].isna().sum())}
    if snapshot is not None:
        # the recipe is read when the API was asked for the token's status, ours at the snapshot: how far apart
        lag = (at[np.isfinite(at) & (at >= snapshot)] - snapshot) / 60.0
        res["status_read_before_snapshot"] = int(len(df) - len(lag))
        if len(lag):
            res["status_read_after_snapshot_min"] = {"min": float(lag.min()), "median": float(np.median(lag)), "max": float(lag.max())}
    return res


def _cohort_block(tables_dir: Path, cohort: str, meta: dict, quotes: dict, committed: dict, n_boot: int):
    tokens = pd.read_parquet(tables_dir / f"{cohort}_tokens.parquet")
    diag = json.loads((tables_dir / f"{cohort}_facts.json").read_text())
    diag["tokens"] = pd.read_parquet(tables_dir / f"{cohort}_diagnostics.parquet")
    block = analysis.analyse(tokens, {**meta, "cohort": cohort}, n_boot=n_boot)
    audit = audit_summary(diag, quotes)
    share = audit.get("analysed_share_of_launches")
    if share is not None and share < 1.0:
        # every launch left out taken as never having reached the floor: the lowest the shares can be
        alive = block["cells"][block["headline_cell"]]["all"]["survival"]
        audit["if_left_out_never_alive"] = {h: alive[h]["survival"] * share for h in ("7", "30") if alive[h].get("observable")}
    block["audit"] = analysis.round_floats(audit)
    f, w, a = analysis.HEADLINE
    head = tokens[(tokens["floor_usd"] == f) & (tokens["silence_h"] == w) & (tokens["anomalous_included"] == a)]
    at = meta.get("snapshot_utc")
    gap = obvious_recipe(head[[c for c in ("token", "launchpad", "weight", "ended", "cause", "alive_at_snapshot") if c in head.columns]], diag["tokens"], n_boot=n_boot,
                         snapshot=datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() if at else None)
    if gap is not None:
        block["obvious_recipe"] = analysis.round_floats(gap)
    if cohort == "listed" and (tables_dir / "stream_launches.parquet").exists():
        st = stream_summary(pd.read_parquet(tables_dir / "stream_launches.parquet"), pd.read_parquet(tables_dir / "stream_stretches.parquet"))
        if st:
            head = block["cells"][block["headline_cell"]]["launchpads"]
            # every launch that never traded taken as never alive: the share alive among all launches
            st["alive_7d_counting_launches_that_never_traded"] = {
                pad: head[pad]["survival"]["7"]["survival"] * x["share_traded"]
                for pad, x in st["by_launchpad"].items()
                if pad in head and head[pad]["survival"]["7"].get("observable") and x.get("share_traded") is not None
            }
            block["audit"]["stream"] = analysis.round_floats(st)
    variants = {}
    narrow = tables_dir / f"{cohort}_narrow_headline.parquet"
    if narrow.exists():
        pads, meta_ = headline_variant(tokens, pd.read_parquet(narrow))
        variants["committed_quote_list"] = pads
        variants["committed_quote_list_meta"] = {"quote_assets": sorted(committed.values()), **meta_}
    alone = tables_dir / f"{cohort}_rows_only_headline.parquet"
    if alone.exists():
        pads, meta_ = headline_variant(tokens, pd.read_parquet(alone))
        variants["rows_only"] = pads
        variants["rows_only_meta"] = meta_
    if variants:
        block["variants"] = analysis.round_floats(variants)
    return block, tokens, diag["tokens"]


def results_from_tables(tables_dir, plan_path, quotes_path="config/quote_assets.json", manifest_path="snapshot/raw_manifest.json", n_boot: int = 2000) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    """Step two, from the token tables alone: every published number.

    The top level is the comparison across launchpads (launches the pool list
    carried); `pump_fun_all_launches` is the cohort taken from the chain. With
    only one of the two present, that one is the top level.
    """
    tables_dir = Path(tables_dir)
    plan = pipeline.Plan.load(plan_path)
    quotes, committed = load_quote_assets(quotes_path), load_committed_quote_assets(quotes_path)
    meta = _meta(plan, quotes, manifest_path)
    blocks = {c: _cohort_block(tables_dir, c, meta, quotes, committed, n_boot) for c in COHORTS if (tables_dir / f"{c}_tokens.parquet").exists()}
    if not blocks:
        raise ValueError("no token has an outcome yet: pull first")
    main = "listed" if "listed" in blocks else "created"
    result, tokens, _ = blocks[main]
    if main == "listed" and "created" in blocks:
        block, ctokens, cdiag = blocks["created"]
        result["pump_fun_all_launches"] = block
        result["two_launch_lists"] = analysis.round_floats(two_lists_check(tokens, ctokens, cdiag))
    frames = pd.concat([b[1].assign(cohort=c) for c, b in blocks.items()], ignore_index=True)
    diags = pd.concat([b[2].assign(cohort=c) for c, b in blocks.items()], ignore_index=True)
    return result, frames, diags


def build_results(raw_root, plan_path, work, quotes_path="config/quote_assets.json", manifest_path="snapshot/raw_manifest.json", n_boot: int = 2000, tables_dir=None) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    """Both steps: stored responses -> token tables -> results. The results are always computed from the
    written tables, so a machine that has only the tables computes exactly the same thing."""
    plan = pipeline.Plan.load(plan_path)
    tables_dir = Path(tables_dir) if tables_dir else Path(work) / "tables"
    build_tables(raw_root, plan, load_quote_assets(quotes_path), load_committed_quote_assets(quotes_path), work, tables_dir)
    return results_from_tables(tables_dir, plan_path, quotes_path, manifest_path, n_boot)


def tables_manifest(tables_dir) -> dict:
    """SHA-256 of every table file: committed to git, so a downloaded copy can be checked against it."""
    return {p.name: {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(Path(tables_dir).glob("*")) if p.is_file()}


def _headline_rows(tokens: pd.DataFrame) -> pd.DataFrame:
    f, w, a = analysis.HEADLINE
    return tokens[(tokens["floor_usd"] == f) & (tokens["silence_h"] == w) & (tokens["anomalous_included"] == a)]


def headline_variant(tokens: pd.DataFrame, other: pd.DataFrame) -> tuple[dict, dict]:
    """Headline-cell survival per launchpad from another set of token outcomes (the same tokens, judged differently).

    Launchpads are grouped exactly as in the headline, so the two sets of numbers line up."""
    main = _headline_rows(tokens).set_index("token")
    var = _headline_rows(other).sort_values("token", kind="mergesort").reset_index(drop=True)
    group_of, _ = analysis.assign_groups(main["launchpad"])
    var = var[var["token"].isin(group_of.index)].reset_index(drop=True)
    groups = pd.Series(group_of.reindex(var["token"]).values, index=var.index)
    cell = analysis.analyse_cell(var, groups, full=False, n_boot=0)
    pads = {}
    for pad, block in cell["launchpads"].items():
        s7, s30 = block["survival"]["7"], block["survival"]["30"]
        pads[pad] = {
            "n": block["n"],
            "7": s7.get("survival"), "7_ci95": [s7.get("ci_low"), s7.get("ci_high")],
            "30": s30.get("survival"), "30_ci95": [s30.get("ci_low"), s30.get("ci_high")],
        }
    both = var.set_index("token")[["ended", "cause", "duration_days"]].join(main[["ended", "cause", "duration_days", "launchpad"]], rsuffix="_main", how="inner")
    differs = (both["ended"] != both["ended_main"]) | (both["ended"] & (both["cause"] != both["cause_main"])) | ((both["duration_days"] - both["duration_days_main"]).abs() > 1e-9)
    meta = {
        "tokens_compared": int(len(both)),
        "tokens_with_a_different_outcome": int(differs.sum()),
        "different_outcomes_by_launchpad": {k: int(v) for k, v in both.loc[differs, "launchpad"].value_counts().sort_index().items()},
    }
    return pads, meta


def quote_list_variant(tokens: pd.DataFrame, narrow: pd.DataFrame, committed: dict) -> dict:
    """Headline-cell survival per launchpad when only the first-listed quote assets count as real liquidity."""
    pads, meta = headline_variant(tokens, narrow)
    return {"committed_quote_list": pads, "committed_quote_list_meta": {"quote_assets": sorted(committed.values()), **meta}}


def write_results(result: dict, path: str | Path = RESULTS) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")


def differences(a, b, path: str = "", limit: int = 40) -> list[str]:
    """Every place two results differ. Numbers must match exactly as published (six decimals)."""
    out: list[str] = []

    def walk(x, y, p):
        if len(out) >= limit:
            return
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y)):
                if k not in x or k not in y:
                    out.append(f"{p}/{k}: only in {'rebuilt' if k in y else 'committed'}")
                else:
                    walk(x[k], y[k], f"{p}/{k}")
        elif isinstance(x, list) and isinstance(y, list):
            if len(x) != len(y):
                out.append(f"{p}: length {len(x)} != {len(y)}")
            else:
                for i, (u, v) in enumerate(zip(x, y)):
                    walk(u, v, f"{p}[{i}]")
        elif x != y:
            out.append(f"{p}: committed {x!r} != rebuilt {y!r}")

    walk(a, b, path)
    return out
