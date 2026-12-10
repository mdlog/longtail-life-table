import json

import httpx
import pytest

from longtail.cg import Budget, BudgetExceeded, CoinGecko, RateLimiter
from longtail.store import RawStore, read_rows

SECRET = "CG-secret-key-value"


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_response_is_stored_before_it_is_returned_and_key_is_never_stored(tmp_path):
    seen_headers = {}

    def handler(request):
        seen_headers.update(request.headers)
        return httpx.Response(200, content=b'{"data":[]}')

    store = RawStore(tmp_path)
    cg = CoinGecko(store, api_key=SECRET, sleep=lambda s: None)
    cg._client = httpx.Client(transport=httpx.MockTransport(handler), headers=cg._client.headers)
    r = cg.get("/onchain/networks/solana/new_pools", {"page": 1}, kind="new_pools")
    store.close()

    assert r.ok and r.json() == {"data": []}
    assert seen_headers["x-cg-pro-api-key"] == SECRET  # sent in the header
    for part in tmp_path.rglob("*.parquet"):
        assert SECRET.encode() not in part.read_bytes()  # and nowhere on disk
    t = read_rows(tmp_path)
    assert t.column("url")[0].as_py() == "https://pro-api.coingecko.com/api/v3/onchain/networks/solana/new_pools"
    assert t.column("body_sha256")[0].as_py() == r.ref.body_sha256


def test_429_waits_for_retry_after_then_retries_and_stores_both_attempts(tmp_path):
    calls = []
    sleeps = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "7"}, content=b'{"status":{"error_code":429}}')
        return httpx.Response(200, content=b'{"ok":true}')

    store = RawStore(tmp_path)
    cg = CoinGecko(store, client=_client(handler), sleep=sleeps.append)
    r = cg.get("/ping", kind="ping")
    store.close()

    assert r.ok and len(calls) == 2
    assert 8.0 in sleeps  # retry-after plus one second
    assert sorted(read_rows(tmp_path).column("status").to_pylist()) == [200, 429]


def test_client_errors_are_not_retried(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, content=b'{"status":{"error_code":401}}')

    cg = CoinGecko(RawStore(tmp_path), client=_client(handler), sleep=lambda s: None)
    assert cg.get("/x", kind="x").status == 401
    assert len(calls) == 1


def test_budget_counts_only_successes_and_stops_at_cap(tmp_path):
    statuses = iter([200, 500, 200, 200])

    def handler(request):
        return httpx.Response(next(statuses), content=b"{}")

    budget = Budget(tmp_path / "budget.json", cap=2)
    cg = CoinGecko(RawStore(tmp_path / "raw"), client=_client(handler), budget=budget, sleep=lambda s: None)
    cg.get("/a", kind="a")                 # 200 -> 1 credit
    cg.get("/b", kind="b")                 # 500 then 200 -> 1 credit
    assert budget.credits == 2
    with pytest.raises(BudgetExceeded):
        cg.get("/c", kind="c")
    saved = json.loads((tmp_path / "budget.json").read_text())
    assert saved["credits"] == 2 and saved["calls"] == 3
    assert Budget(tmp_path / "budget.json", cap=2).credits == 2  # survives a restart


def test_rate_limiter_spaces_calls_evenly():
    now = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    rl = RateLimiter(per_minute=60, clock=lambda: now[0], sleep=sleep)
    for _ in range(4):
        rl.wait()
    assert slept == [pytest.approx(1.0)] * 3  # first call is free, then one per second
