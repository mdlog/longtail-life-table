"""The figure and the page, built from a simulated results file."""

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
    assert f"n = {results['meta']['tokens']:,} tokens" in svg
    assert "Simulated data" in svg                          # simulated numbers always say so on the figure itself
    assert "Kaplan-Meier" in svg and "95%" in svg and "launched on Solana launchpads between" in svg


def test_every_number_drawn_on_the_figure_comes_from_the_results_file(results):
    svg = figure.build_svg(results)
    head = results["cells"][results["headline_cell"]]["launchpads"]
    for pad, g in head.items():
        for h in ("7", "30"):
            s = g["survival"][h]
            if s.get("observable"):
                assert f">{figure.pct(s['survival'])}<" in svg, (pad, h)
        assert f"n = {g['n']:,}" in svg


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
    html_ = page.build_page(results, reg, [{"snapshot_utc": "2026-12-13T00:00:00Z", "tokens": 10, "alive_7d": {"pump-fun": 0.04}}], repo_url="https://example.org/r")
    assert "Data by CoinGecko API" in html_ and "<svg" in html_
    assert "✕ Failed" in html_ and "Coverage was 61%." in html_          # a failed check is shown as failed
    assert "○ Not run yet" in html_                                        # checks with no entry are not hidden
    assert html_.count('class="id"') == 7
    assert "https://example.org/r/blob/main/METHODS.md" in html_
    assert not re.search(r"\bNaN\b|>None<|None</td>|>nan<", html_)


def test_page_without_results_says_so_and_invents_nothing():
    html_ = page.build_page(None, {}, [])
    assert "No result yet" in html_ and "<svg" not in html_
    assert "%" not in re.sub(r"<style>.*?</style>", "", html_, flags=re.S).replace("95%", "")   # no numbers without data
