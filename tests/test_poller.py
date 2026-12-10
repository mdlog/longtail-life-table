import json

from longtail.poller import SeenSet, poll_cycle


class FakeResponse:
    def __init__(self, status, addresses):
        self.status, self.ok = status, status == 200
        self._a = addresses

    def json(self):
        return {"data": [{"attributes": {"address": a}} for a in self._a]}


class FakeCG:
    def __init__(self, pages):
        self.pages, self.requested = pages, []

    def get(self, path, params, **kw):
        self.requested.append(params["page"])
        page = self.pages.get(params["page"])
        return FakeResponse(429, []) if page is None else FakeResponse(200, page)


def test_first_cycle_reads_every_page_and_is_not_called_a_gap():
    seen = SeenSet()
    cg = FakeCG({1: ["e", "d"], 2: ["c", "b"], 3: ["a"]})
    s = poll_cycle(cg, seen, "solana", max_pages=3, cycle=1)
    assert cg.requested == [1, 2, 3]
    assert s["new"] == 5 and s["first_cycle"] and not s["possible_gap"]


def test_stops_at_the_first_page_that_overlaps_what_was_seen():
    seen = SeenSet()
    for a in ["a", "b", "c"]:
        seen.add(a)
    cg = FakeCG({1: ["f", "e"], 2: ["d", "c"], 3: ["b", "a"]})
    s = poll_cycle(cg, seen, "solana", max_pages=4, cycle=2)
    assert cg.requested == [1, 2]
    assert s["new"] == 3 and s["reached_seen"] and not s["possible_gap"]


def test_running_out_of_pages_without_overlap_is_flagged_as_possible_gap():
    seen = SeenSet()
    seen.add("old")
    cg = FakeCG({1: ["z", "y"], 2: ["x", "w"]})
    s = poll_cycle(cg, seen, "solana", max_pages=2, cycle=3)
    assert s["possible_gap"] and s["new"] == 4


def test_rate_limited_page_is_recorded_and_flagged():
    seen = SeenSet()
    seen.add("old")
    s = poll_cycle(FakeCG({1: ["n"]}), seen, "solana", max_pages=3, cycle=4)
    assert s["errors"] == [{"page": 2, "status": 429}]
    assert s["possible_gap"]


def test_seen_set_is_bounded_and_survives_a_restart(tmp_path):
    s = SeenSet(maxlen=3)
    for a in "abcd":
        s.add(a)
    assert "a" not in s and len(s) == 3
    s.dump(tmp_path / "seen.json")
    assert json.loads((tmp_path / "seen.json").read_text()) == ["b", "c", "d"]
    assert "d" in SeenSet.load(tmp_path / "seen.json")
