import json

from longtail.panel import AGES, due_readings, ingest_new_pools, run
from longtail.store import RawStore, read_rows


def _list_body(pools):
    return json.dumps({"data": [
        {"attributes": {"address": a, "pool_created_at": created}, "relationships": {"dex": {"data": {"id": dex}}}}
        for a, created, dex in pools
    ]}).encode()


def _put(store, body, status=200):
    store.append(source="coingecko-keyless", kind="new_pools", method="GET", url="u", params={}, status=status, body=body)
    store.flush()


def test_ingest_takes_only_pump_fun_pools_from_successful_responses_and_reads_each_part_once(tmp_path):
    store = RawStore(tmp_path)
    _put(store, _list_body([("curveA", "2026-12-10T00:00:00Z", "pump-fun"), ("poolB", "2026-12-10T00:00:00Z", "pumpswap")]))
    _put(store, b'{"status":{"error_code":401}}', status=401)
    state = {"pools": {}, "parts_done": []}
    assert ingest_new_pools(tmp_path, state) == 1
    assert list(state["pools"]) == ["curveA"] and state["pools"]["curveA"]["created"] == 1796860800.0
    assert ingest_new_pools(tmp_path, state) == 0          # nothing new: parts are not re-read
    _put(store, _list_body([("curveC", "2026-12-10T00:01:00Z", "pump-fun"), ("curveA", "2026-12-10T00:00:00Z", "pump-fun")]))
    assert ingest_new_pools(tmp_path, state) == 1


def test_readings_fall_due_at_each_age_and_expire_after_their_window():
    state = {"pools": {"a": {"created": 0.0, "done": []}}}
    assert due_readings(state, now=300) == {}                         # too young
    assert due_readings(state, now=650) == {600: ["a"]}               # 10-minute reading due
    state["pools"]["a"]["done"].append(600)
    assert due_readings(state, now=650) == {}
    assert due_readings(state, now=3700) == {3600: ["a"]}
    # Not taken in time: at 2 hours the 1-hour reading is past its 25% window and is marked missed.
    assert due_readings(state, now=7200) == {}
    assert state["pools"]["a"]["missed"] == [3600] and 3600 in state["pools"]["a"]["done"]


class _FakeRpc:
    def __init__(self, store):
        self.store, self.calls = store, []

    def call(self, method, params, kind=None, **kw):
        self.calls.append((kind, list(params[0])))
        self.store.append(source="solana-rpc", kind=kind, method="POST", url="rpc", params={"method": method, "params": params}, status=200, body=b'{"result":{}}')


def test_panel_cycle_reads_due_pools_in_batches_of_100_and_stores_the_response(tmp_path):
    raw, work = tmp_path / "raw", tmp_path / "work"
    store = RawStore(raw)
    _put(store, _list_body([(f"curve{i}", "2026-12-10T00:00:00Z", "pump-fun") for i in range(130)]))
    rpc = _FakeRpc(store)
    run(store, rpc, raw, work, max_cycles=1, clock=lambda: 1796860800.0 + 620)
    assert [(k, len(a)) for k, a in rpc.calls] == [("panel_age_600", 100), ("panel_age_600", 30)]
    state = json.loads((work / "state.json").read_text())
    assert all(p["done"] == [600] for p in state["pools"].values())
    assert read_rows(raw, source="solana-rpc", kind="panel_age_600").num_rows == 2
    # A second cycle at the same moment owes nothing more.
    run(store, rpc, raw, work, max_cycles=1, clock=lambda: 1796860800.0 + 630)
    assert len(rpc.calls) == 2
    assert AGES == (600, 3600, 21600, 86400, 259200)
