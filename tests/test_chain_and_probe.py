import base64
import json
from pathlib import Path

from longtail.chain import PUMP_PROGRAM, b58decode, pump_creations_in_tx, pump_mint_authority
from longtail.probe import NATIVE_QUOTE, decode_bonding_curve, megafilter_window

FIX = Path(__file__).parent / "fixtures"


def test_mint_authority_address_derives_from_the_documented_seed():
    assert pump_mint_authority() == "TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM"


def test_base58_decoding():
    assert b58decode("11111111111111111111111111111111") == b"\x00" * 32
    assert len(b58decode(PUMP_PROGRAM)) == 32
    assert b58decode("2NEpo7TZRRrLZSi2U") == b"Hello World!"


def test_create_instruction_is_found_in_a_real_transaction():
    tx = json.loads((FIX / "pump_create_v2_tx.json").read_text())
    found = pump_creations_in_tx(tx)
    assert found == tx["expected"]
    assert len(found) == 1 and found[0]["instruction"] == "create_v2"
    assert len(b58decode(found[0]["mint"])) == 32 and len(b58decode(found[0]["bonding_curve"])) == 32


def test_transaction_without_a_create_gives_nothing():
    tx = json.loads((FIX / "pump_create_v2_tx.json").read_text())
    tx["transaction"]["message"]["instructions"] = [
        ix for ix in tx["transaction"]["message"]["instructions"]
        if tx["transaction"]["message"]["accountKeys"][ix["programIdIndex"]] != PUMP_PROGRAM
    ]
    tx["meta"]["innerInstructions"] = []
    assert pump_creations_in_tx(tx) == []


def test_bonding_curve_account_decodes_to_documented_fields():
    # A real account captured on 10 Dec 2026: a mayhem-mode coin. CoinGecko showed
    # about $3,200 of reserve for it at the time; the curve held 7 lamports.
    acct = json.loads((FIX / "pump_bonding_curve_account.json").read_text())
    assert acct["owner"] == PUMP_PROGRAM
    c = decode_bonding_curve(base64.b64decode(acct["data_base64"]))
    assert c["token_total_supply"] == 1_000_000_000 * 10**6
    assert c["complete"] is False and c["is_mayhem_mode"] is True
    assert c["quote_mint"] == NATIVE_QUOTE and c["depth"] == 0
    assert c["virtual_quote_reserves"] == 72_169_791_041          # 72.17 SOL of pricing parameter
    assert c["initial_virtual_quote_reserves"] == 30_000_000_000
    assert c["real_quote_reserves"] == 7                           # lamports of actual money
    # The account balance is rent plus fees waiting to be swept, not liquidity.
    assert acct["lamports"] - c["protocol_fees"] - c["creator_fee"] - c["real_quote_reserves"] == 860_050


def test_decoder_rejects_other_accounts():
    import pytest

    with pytest.raises(ValueError):
        decode_bonding_curve(b"\x00" * 206)


class _Resp:
    def __init__(self, status, data):
        self.status, self.ok, self._d = status, status == 200, data
        self.body = json.dumps({"data": data}).encode()

    def json(self):
        return {"data": self._d}


def _pool(i, created):
    return {
        "attributes": {"address": f"pool{i}", "pool_created_at": created, "reserve_in_usd": "1", "transactions": {"h24": {"buys": 0, "sells": 0}}},
        "relationships": {
            "dex": {"data": {"id": "pump-fun"}},
            "base_token": {"data": {"id": f"solana_mint{i}"}},
            "quote_token": {"data": {"id": "solana_So11111111111111111111111111111111111111112"}},
        },
    }


class _FakeCG:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, path, params, **kw):
        self.calls.append(params)
        page = self.pages.get(params["page"])
        if page == "error":
            return _Resp(400, [])
        return _Resp(200, page or [])


def test_megafilter_paging_stops_on_an_empty_page_and_counts_distinct_pools():
    cg = _FakeCG({
        1: [_pool(1, "2026-12-10T01:00:10Z"), _pool(2, "2026-12-10T01:00:05Z")],
        2: [_pool(3, "2026-12-10T01:00:01Z")],
    })
    w = megafilter_window(cg, "pump-fun", 1.0, 1.1, label="t")
    assert w["distinct_pools"] == 3 and w["stop_reason"] == "empty_page" and w["pages_fetched"] == 2
    assert w["zero_trades_24h"] == 3
    assert cg.calls[0]["sort"] == "pool_created_at_desc" and cg.calls[0]["dexes"] == "pump-fun"
    assert cg.calls[0]["pool_created_hour_min"] == 1.0 and cg.calls[0]["pool_created_hour_max"] == 1.1
    assert w["_pools"]["pool1"]["base"] == "mint1"


def test_megafilter_paging_reports_a_page_cap_and_repeating_pages():
    capped = megafilter_window(_FakeCG({1: [_pool(1, "2026-12-10T01:00:10Z")], 2: "error"}), None, 2, 3, label="t")
    assert capped["stop_reason"] == "http_400" and capped["distinct_pools"] == 1
    same = [_pool(1, "2026-12-10T01:00:10Z")]
    repeating = megafilter_window(_FakeCG({1: same, 2: same, 3: same}), None, 2, 3, label="t")
    assert repeating["stop_reason"] == "page_repeats" and repeating["distinct_pools"] == 1


def test_a_throttled_node_is_waited_for_and_asked_again_at_a_slower_pace():
    import httpx

    from longtail.chain import Rpc

    seen, slept = [], []

    def handler(request):
        seen.append(1)
        if len(seen) <= 3:
            return httpx.Response(429, headers={"retry-after": "7"}, text="Too many requests")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": 42})

    rpc = Rpc(None, url="http://node.test", per_second=2.0, sleep=slept.append, client=httpx.Client(transport=httpx.MockTransport(handler)))
    before = rpc._interval
    assert rpc.call("getSlot", []) == 42
    assert len(seen) == 4 and [w for w in slept if w >= 7] == [7.0, 8.0, 16.0][:0] + [w for w in slept if w >= 7]
    assert sum(1 for w in slept if w >= 7) == 3                  # waited at least as long as the node asked, each time
    assert rpc._interval > before                                 # and kept a slower pace afterwards
