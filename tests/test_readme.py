"""The README's Status section is written from the results and the register, and nothing else in the file changes."""

import json
from pathlib import Path

import pytest

from longtail import figure, readme
from longtail.page import per10k

REF = Path(__file__).parent.parent / "checks" / "6f_rehearsal_results.json"


def test_the_status_section_carries_the_published_numbers_and_leaves_the_rest_alone(tmp_path):
    results = json.loads(REF.read_text())
    register = {"a": {"status": "passed", "title": "Launches counted", "evidence": "checks/6a_coverage.json"},
                "f": {"status": "failed", "title": "Rebuilt on a clean machine", "evidence": "https://github.com/x/y/actions/runs/1"}}
    (tmp_path / "results.json").write_text(json.dumps(results))
    (tmp_path / "register.json").write_text(json.dumps(register))
    doc = tmp_path / "README.md"
    doc.write_text(f"# Title\n\nbefore\n\n## Status\n\n{readme.START}\nold numbers\n{readme.END}\n\n## Next\n\nafter\n")
    assert readme.update_readme(doc, tmp_path / "results.json", tmp_path / "register.json")
    text = doc.read_text()
    assert text.startswith("# Title\n\nbefore\n\n## Status\n\n") and text.endswith("\n\n## Next\n\nafter\n") and "old numbers" not in text
    assert figure.headline(results) in text
    head = results["cells"][results["headline_cell"]]
    for pad, g in head["launchpads"].items():
        assert f"| {figure.display_name(pad)} | {g['n']:,} | {per10k(g['survival']['7']['survival'])} in 10,000 (" in text
    gap = results["obvious_recipe"]["groups"]["all"]
    assert f"{per10k(gap['obvious']['share'])} alive in 10,000" in text
    assert "| a | Launches counted | passed | [`checks/6a_coverage.json`](checks/6a_coverage.json) |" in text
    assert "| f | Rebuilt on a clean machine | failed | [run](https://github.com/x/y/actions/runs/1) |" in text
    assert not readme.update_readme(doc, tmp_path / "results.json", tmp_path / "register.json")      # nothing new: nothing written
    doc.write_text("# no markers\n")
    with pytest.raises(ValueError):
        readme.update_readme(doc, tmp_path / "results.json", tmp_path / "register.json")
