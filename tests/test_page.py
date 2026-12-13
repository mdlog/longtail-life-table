"""The figure and the page, built from a simulated results file."""

import html
import copy
import json
import re
import xml.dom.minidom
from pathlib import Path

import pytest

from longtail import figure, page

REF = Path(__file__).parent.parent / "checks" / "6f_rehearsal_results.json"


@pytest.fixture(scope="module")
def results():
    return json.loads(REF.read_text())


def test_figure_is_well_formed_and_carries_what_a_lone_screenshot_needs(results):
    svg = figure.build_svg(results)
    xml.dom.minidom.parseString(svg)                       # well-formed
    assert "Data by CoinGecko API" in svg
    assert f"(n = {results['meta']['tokens']:,})" in svg
    assert "Simulated data" in svg                          # simulated numbers always say so on the figure itself
    assert "Kaplan-Meier" in svg and "95%" in svg and "Solana launchpad tokens" in svg
    assert "Launches that had traded at least once, " in svg and "Every pump.fun launch, counted on Solana, " in svg
    assert re.search(r"\d+ (to \d+ )?[A-Z][a-z]{2}( \d{4})? to \d+ [A-Z][a-z]{2} \d{4}", svg)      # the launch dates


def test_every_number_drawn_on_the_figure_comes_from_the_results_file(results):
    svg = figure.build_svg(results)
    head = results["cells"][results["headline_cell"]]["launchpads"]
    for pad, g in head.items():
        for h in ("7", "30"):
            s = g["survival"][h]
            if s.get("observable"):
                assert f">{figure.pct(s['survival'])}<" in svg, (pad, h)
        assert f"n = {g['n']:,}" in svg


def test_both_cohorts_are_drawn_and_every_number_of_the_chain_cohort_is_from_the_results_file(results):
    svg = figure.build_svg(results)
    chain = results["pump_fun_all_launches"]
    g = chain["cells"][chain["headline_cell"]]["launchpads"]["pump-fun"]
    assert "pump.fun, all launches" in svg and f"n = {g['n']:,}" in svg
    for h in ("7", "30"):
        if g["survival"][h].get("observable"):
            assert f">{html.escape(figure.alive_text(g['survival'][h], short=True))}<" in svg
    assert f"sampled from {chain['audit']['chain_listing']['launches']:,}" in svg


def test_a_horizon_nobody_was_followed_to_is_said_to_be_unanswerable_not_drawn(results):
    r = copy.deepcopy(results)
    for c in r["cells"].values():
        for g in list(c["launchpads"].values()) + [c["all"]]:
            g["survival"]["30"] = {"observable": False}
    svg = figure.build_svg(r)
    xml.dom.minidom.parseString(svg)
    assert "30 days cannot be answered for these" in svg and "Still alive after 7 days" in svg
    assert "What became of them by day 7" in svg


def test_the_chain_cohort_alone_makes_a_figure_and_a_headline(results):
    alone = copy.deepcopy(results["pump_fun_all_launches"])
    svg = figure.build_svg(alone)
    xml.dom.minidom.parseString(svg)
    assert "of pump.fun tokens still have real liquidity" in figure.headline(alone)
    assert "Data by CoinGecko API" in svg


def test_headline_names_the_extremes_only_when_that_pair_is_separated(results):
    r = copy.deepcopy(results)
    head = r["cells"][r["headline_cell"]]
    order = [p for p in figure.ordered_launchpads(head) if p != "other"]
    r["conclusion"]["separated_pairs"] = [[order[0], order[-1]]]
    assert "against" in figure.headline(r) and figure.display_name(order[0]) in figure.headline(r)
    r["conclusion"]["separated_pairs"] = []
    text = figure.headline(r)
    assert "does not separate the launchpads" in text and figure.display_name(order[0]) not in text


def test_percentages_keep_two_decimals_below_one_percent():
    assert figure.pct(0.136) == "13.6%" and figure.pct(0.0031) == "0.31%" and figure.pct(0.85, 0) == "85%"


def test_page_shows_results_checks_and_credit(results):
    reg = {"d": {"title": "t", "status": "passed", "result": "Recovered 3.70% as 3.69%.", "updated_utc": "2026-12-10T00:00:00Z"},
           "a": {"title": "t", "status": "failed", "result": "Coverage was 61%.", "updated_utc": "2026-12-12T00:00:00Z"}}
    html_ = page.build_page(results, reg, [{"snapshot_utc": "2026-12-13T00:00:00Z", "tokens": 10, "alive_7d": {"pump-fun": 0.04}, "pump_fun_all_launches": {"tokens": 5, "alive_7d": 0.03, "alive_30d": None}}], repo_url="https://example.org/r")
    assert "Data by CoinGecko API" in html_ and "<svg" in html_
    assert "pump.fun from the two launch lists" in html_ and "Every pump.fun launch, counted on Solana" in html_
    assert "had a trade after the last trade CoinGecko reports for the token" in html_ and "squared with the balance CoinGecko reports for each pool" in html_ and "From rows alone" in html_
    assert "✕ Failed" in html_ and "Coverage was 61%." in html_          # a failed check is shown as failed
    assert "○ Not run yet" in html_                                        # checks with no entry are not hidden
    assert html_.count('class="id"') == 7
    assert "https://example.org/r/blob/main/METHODS.md" in html_
    assert not re.search(r"\bNaN\b|>None<|None</td>|>nan<", html_)


def test_page_without_results_says_so_and_invents_nothing():
    html_ = page.build_page(None, {}, [])
    assert "No result yet" in html_ and "<svg" not in html_
    assert "%" not in re.sub(r"<(style|script)\b.*?</\1>", "", html_, flags=re.S).replace("95%", "")   # no numbers without data (code aside)
    assert 'id="field"' not in html_ and "per 10,000" not in html_


def test_the_stream_line_gives_the_share_that_traded_and_the_lower_figure(results):
    r = copy.deepcopy(results)
    pads = list(r["cells"][r["headline_cell"]]["launchpads"])[:2]
    r["audit"]["stream"] = {
        "announced": 5000, "announced_while_connected": 4800, "first_utc": "2026-12-10T06:10:00Z", "last_utc": "2026-12-12T23:00:00Z",
        "connected_hours": 60.4, "launchpad_unknown": 0, "announced_by_launchpad": {pads[0]: 4000, pads[1]: 800},
        "by_launchpad": {pads[0]: {"announced": 3000, "in_pool_list": 900, "share_traded": 0.3, "share_traded_ci95": [0.28, 0.32]}, pads[1]: {"announced": 12, "in_pool_list": 3}},
        "alive_7d_counting_launches_that_never_traded": {pads[0]: 0.012},
        "pump_fun_announced_vs_chain": {"hours": 60.0, "announced": 80000, "on_chain": 100000, "share": 0.8},
    }
    html_ = page.build_page(r, {}, [], repo_url="https://example.org/r")
    assert "new-token stream announced 5,000 launches" in html_ and "30.0% of 3,000" in html_
    assert "share alive at 7 days becomes" in html_ and "1.2%" in html_
    assert "Solana shows 100,000 (80.0%)" in html_
    assert figure.display_name(pads[1]) + " " not in html_.split("new-token stream")[1].split("Counting")[0]   # too few to give a share


def test_the_evidence_files_the_checks_link_to_are_copied_next_to_the_page(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / "6a_coverage.json").write_text('{"passed": true}')
    register = {
        "a": {"evidence": "checks/6a_coverage.json"},
        "f": {"evidence": "https://github.com/example/repo/actions/runs/1"},
        "g": {},
        "x": {"evidence": "../outside.json"},
    }
    page.copy_evidence(register, tmp_path / "site")
    assert (tmp_path / "site" / "checks" / "6a_coverage.json").read_text() == '{"passed": true}'
    assert [p.relative_to(tmp_path / "site").as_posix() for p in (tmp_path / "site").rglob("*") if p.is_file()] == ["checks/6a_coverage.json"]


def test_the_field_and_the_life_table_read_every_number_from_the_curves(results):
    html_ = page.build_page(results, {}, [], repo_url="https://example.org/r")
    chain = figure.chain_block(results)
    g = chain["cells"][chain["headline_cell"]]["all"]
    data = json.loads(re.search(r'<script type="application/json" id="field-data">(.*?)</script>', html_, re.S).group(1))
    assert data["held"] == round(g["curve"][0][1] * 10_000)                       # alive at age 0: ever reached the floor
    seven = next(s for s in data["stops"] if s["label"] == "7 days")
    assert seven["n"] == min(round(g["survival"]["7"]["survival"] * 10_000), data["held"])
    assert [s["n"] for s in data["stops"]] == sorted((s["n"] for s in data["stops"]), reverse=True)   # a curve never rises
    assert "Launchpad by launchpad" in html_ and 'class="life"' in html_
    head = results["cells"][results["headline_cell"]]
    pad = figure.ordered_launchpads(head)[0]
    at_day = page.alive_at(head["launchpads"][pad], 1.0)
    assert at_day is not None and f">{page.per10k(at_day['s'])}<span class=\"sr\">" in html_


def test_an_age_nobody_was_followed_to_reads_not_yet_and_30_days_is_not_offered_for_the_pool_list(results):
    r = copy.deepcopy(results)
    head = r["cells"][r["headline_cell"]]
    for g in list(head["launchpads"].values()) + [head["all"]]:
        g["max_followup_days"] = 0.5
        for h in ("7", "30"):
            g["survival"][h] = {"observable": False}
    html_ = page.build_page(r, {}, [], repo_url="https://example.org/r")
    life = html_.split('class="life"')[1].split("</table>")[0]
    assert "not yet" in life and "<th>30 days</th>" not in life and "<th>7 days</th>" in life
    assert page.alive_at(head["all"], 1.0) is None and page.alive_at(head["all"], 0.25) is not None
    assert page.per10k(0.0) == "0" and page.per10k(0.000197) == "2.0" and page.per10k(0.0233) == "233"


def test_the_obvious_recipe_is_shown_beside_ours_whichever_way_it_comes_out():
    from longtail.page import _gap

    def group(tokens, obvious, ours, only_cause=None, missed=0):
        pa, pb = obvious / tokens, ours / tokens
        return {"tokens": tokens, "obvious": {"alive": obvious, "share": pa, "ci95": [pa * 0.8, pa * 1.2]}, "ours": {"alive": ours, "share": pb, "ci95": [pb * 0.8, pb * 1.2]},
                "difference": {"share": pa - pb, "ci95": [pa - pb - 0.001, pa - pb + 0.001]}, "ratio": {"value": pa / pb if pb else None, "ci95": [2.0, 4.0] if pb else [None, None], "resamples_with_a_ratio": 2000},
                "both_alive": min(obvious, ours) - missed, "obvious_alive_ours_not_alive": only_cause or {}, "ours_alive_obvious_dead": missed}

    def results(all_group, pads):
        return {"obvious_recipe": {"recipe": "x", "floor_usd": 5000.0, "silence_h": 24, "resamples": 2000, "groups": {**pads, "all": all_group}}}

    more = _gap(results(group(10_000, 300, 100, {"never_reached_floor": 180, "trading_stopped": 20}), {"pump-fun": group(6_000, 200, 50), "meteora-dbc": group(4_000, 100, 50)}))
    assert "300 in 10,000" in more and "100 in 10,000" in more and "3.0 times as many" in more
    assert "180 never held" in more and "pump.fun" in more and "Meteora" in more
    fewer = _gap(results(group(10_000, 50, 100, missed=60), {"pump-fun": group(10_000, 50, 100, missed=60)}))
    assert "half as many" in fewer or "0.5 times as many" in fewer
    assert "60" in fewer and "misses" in fewer
    none = _gap(results(group(10_000, 40, 0, {"never_reached_floor": 40}), {"pump-fun": group(10_000, 40, 0)}))
    assert "this study counts none" in none
    empty = _gap(results(group(10_000, 40, 10, {"never_reached_floor": 30}), {"pump-fun": group(9_000, 40, 10), "letsbonk-fun": group(1_000, 0, 0)}))
    assert "neither counts any" in empty and empty.count("this study counts none") == 0
    one = group(10_000, 5, 1, {"never_reached_floor": 4})
    one["ratio"].update({"ci95": [1.4, None], "resamples_where_this_study_counts_none": 749})
    open_ended = _gap(results(one, {"pump-fun": group(10_000, 5, 1)}))
    assert "at least 1.4 times, with no upper bound" in open_ended and "749 of 2,000 resamples" in open_ended
    assert _gap({}) == ""


def test_the_page_says_when_the_last_round_is_and_promises_no_round_after_it(results):
    before = copy.deepcopy(results)
    before["meta"]["snapshot_utc"] = "2026-12-11T01:49:07Z"
    before["meta"]["simulated"] = False                      # a simulated rehearsal says nothing about rounds
    assert "last round of data" not in page.build_page(results, {}, [])
    html_before = page.build_page(before, {}, [])
    assert "last round of data is pulled on 15 December 2026" in html_before
    after = copy.deepcopy(results)
    after["meta"]["snapshot_utc"] = "2026-12-15T01:31:00Z"
    after["meta"]["simulated"] = False
    html_after = page.build_page(after, {}, [])
    assert "last round of data was pulled on 15 December 2026" in html_after and "not a full one" in html_after
    for text in (html_before, html_after):
        assert "each daily run follows them further" not in text and "Each daily rerun corrects" not in text
