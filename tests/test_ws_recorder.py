"""The stream recorder against a local stand-in for the CoinGecko WebSocket server."""

import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from longtail.store import RawStore, read_rows
from longtail.ws_recorder import IDENTIFIER, _run, subscribe_frames

KEY = "CG-test-secret"
EVENTS = [
    '{"c":"G4","ty":"launchpad_new","n":"solana","ta":"MintA","tn":"A","tsy":"A","pa":"PoolA","fpa":null,"t":1796616643}',
    '{"c":"G4","ty":"launchpad_graduated","n":"solana","ta":"MintA","tn":"A","tsy":"A","pa":"PoolB","fpa":"PoolA","t":1796616848}',
    '{"c":"G4",  "ty":"dex_new","n":"solana","ta":"MintC","tn":null,"tsy":null,"pa":"PoolC","fpa":null,"t":1796616795}',
]


def test_subscribe_frames_match_the_documented_protocol():
    sub, flt = (json.loads(f) for f in subscribe_frames(["solana"]))
    assert sub == {"command": "subscribe", "identifier": IDENTIFIER}
    assert json.loads(IDENTIFIER) == {"channel": "OnchainNewToken"}
    assert flt["command"] == "message" and flt["identifier"] == IDENTIFIER
    assert json.loads(flt["data"]) == {
        "network_ids": ["solana"],
        "event_types": ["launchpad_new", "launchpad_graduated", "dex_new"],
        "action": "set_filter",
    }


def _recorder_run(tmp_path, handler, sessions):
    async def main():
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            store = RawStore(tmp_path / "raw")
            await _run(store, KEY, tmp_path / "work", "solana", url=f"ws://127.0.0.1:{port}/v1", max_sessions=sessions)

    asyncio.run(main())


def test_frames_are_stored_unchanged_and_the_key_is_stored_nowhere(tmp_path):
    received = {"headers": None, "commands": []}

    async def handler(ws):
        received["headers"] = ws.request.headers.get("x-cg-pro-api-key")
        await ws.send('{"code":3000,"message":"Connection established","uuid":"sid"}')
        for _ in range(2):
            received["commands"].append(json.loads(await ws.recv())["command"])
        for e in EVENTS:
            await ws.send(e)
        await ws.close()

    _recorder_run(tmp_path, handler, sessions=1)

    assert received["headers"] == KEY                    # sent in the header
    assert received["commands"] == ["subscribe", "message"]
    bodies = read_rows(tmp_path / "raw", kind="onchain_new_token").column("body").to_pylist()
    assert [b.decode() for b in bodies[1:]] == EVENTS    # byte for byte, odd spacing included
    for f in list((tmp_path / "raw").rglob("*.parquet")) + list((tmp_path / "work").glob("*")):
        assert KEY.encode() not in f.read_bytes()


def test_reconnects_after_a_drop_and_logs_the_gap(tmp_path):
    sessions = {"n": 0}

    async def handler(ws):
        sessions["n"] += 1
        await ws.recv(); await ws.recv()
        await ws.send(EVENTS[0])
        await ws.close()

    _recorder_run(tmp_path, handler, sessions=2)

    assert sessions["n"] == 2
    log = [json.loads(l) for l in (tmp_path / "work" / "connection_log.jsonl").read_text().splitlines()]
    assert [e["event"] for e in log] == [
        "connected", "closed_by_server", "disconnected",
        "connected", "closed_by_server", "disconnected", "stopped",
    ]
    assert all(e["frames"] == 1 for e in log if e["event"] == "disconnected")   # frame counts survive the drop
    assert read_rows(tmp_path / "raw").num_rows == 2


def test_falls_back_to_the_query_string_when_header_auth_is_refused(tmp_path):
    seen = []

    async def handler(ws):
        seen.append("query" if "x_cg_pro_api_key=" + KEY in ws.request.path else "header")
        if seen[-1] == "header":
            await ws.close(code=1008)
            return
        await ws.recv(); await ws.recv()
        await ws.send(EVENTS[0])
        await ws.close()

    from websockets.http11 import Response
    from websockets.datastructures import Headers

    def refuse_header_auth(connection, request):
        if "x_cg_pro_api_key=" not in request.path:
            seen.append("header-refused")
            return Response(401, "Unauthorized", Headers(), b"")
        return None

    async def main():
        async with serve(handler, "127.0.0.1", 0, process_request=refuse_header_auth) as server:
            port = server.sockets[0].getsockname()[1]
            await _run(RawStore(tmp_path / "raw"), KEY, tmp_path / "work", "solana", url=f"ws://127.0.0.1:{port}/v1", max_sessions=2)

    asyncio.run(main())
    assert seen == ["header-refused", "query"]
    log = (tmp_path / "work" / "connection_log.jsonl").read_text()
    assert KEY not in log and '"auth": "query"' in log
    assert read_rows(tmp_path / "raw").num_rows == 1
