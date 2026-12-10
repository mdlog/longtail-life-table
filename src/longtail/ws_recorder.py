"""Recorder for the OnchainNewToken WebSocket channel.

Protocol, from docs.coingecko.com/websocket/onchainnewtoken:

1. connect to wss://stream.coingecko.com/v1 with the key in the
   `x-cg-pro-api-key` header,
2. subscribe:  {"command":"subscribe","identifier":"{\"channel\":\"OnchainNewToken\"}"}
3. set filter: {"command":"message","identifier":...,"data":"{\"network_ids\":[...],\"action\":\"set_filter\"}"}

Events are `launchpad_new`, `launchpad_graduated` and `dex_new`. Every frame
received is written unchanged to the raw store. Disconnections are logged with
their start and end, because a gap in this record cannot be refilled from the
stream itself and has to be visible later.
"""

from __future__ import annotations

import asyncio
import json
import signal
from pathlib import Path

from .store import RawStore, utcnow

WS_URL = "wss://stream.coingecko.com/v1"
IDENTIFIER = json.dumps({"channel": "OnchainNewToken"}, separators=(",", ":"))


def subscribe_frames(network_ids: list[str]) -> list[str]:
    return [
        json.dumps({"command": "subscribe", "identifier": IDENTIFIER}, separators=(",", ":")),
        json.dumps(
            {
                "command": "message",
                "identifier": IDENTIFIER,
                "data": json.dumps(
                    {
                        "network_ids": network_ids,
                        "event_types": ["launchpad_new", "launchpad_graduated", "dex_new"],
                        "action": "set_filter",
                    },
                    separators=(",", ":"),
                ),
            },
            separators=(",", ":"),
        ),
    ]


def _log(path: Path, event: str, **fields) -> None:
    with open(path, "a") as f:
        f.write(json.dumps({"at": utcnow().isoformat(), "event": event, **fields}, sort_keys=True) + "\n")


async def _session(store: RawStore, key: str, network: str, log_path: Path, stop: asyncio.Event) -> int:
    from websockets.asyncio.client import connect

    frames = 0
    async with connect(
        WS_URL,
        additional_headers={"x-cg-pro-api-key": key},
        ping_interval=None,  # the server pings every 10 s; the library answers with pongs
        max_size=2**22,
    ) as ws:
        _log(log_path, "connected")
        for frame in subscribe_frames([network]):
            await ws.send(frame)
        while not stop.is_set():
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=120.0)
            except asyncio.TimeoutError:
                # Solana lists a new token every couple of seconds; two silent minutes means a dead link.
                _log(log_path, "silent_timeout", frames=frames)
                return frames
            body = msg.encode() if isinstance(msg, str) else bytes(msg)
            store.append(
                source="coingecko-ws",
                kind="onchain_new_token",
                method="WS",
                url=WS_URL,
                params={"channel": "OnchainNewToken", "network_ids": [network]},
                status=200,
                body=body,
            )
            frames += 1
    return frames


async def _run(store: RawStore, key: str, work: Path, network: str) -> None:
    work.mkdir(parents=True, exist_ok=True)
    log_path = work / "connection_log.jsonl"
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    async def flusher():
        while not stop.is_set():
            await asyncio.sleep(30)
            store.flush()

    flush_task = asyncio.create_task(flusher())
    backoff = 1.0
    while not stop.is_set():
        try:
            frames = await _session(store, key, network, log_path, stop)
            _log(log_path, "disconnected", frames=frames)
            backoff = 1.0 if frames else min(60.0, backoff * 2)
        except Exception as e:
            _log(log_path, "error", detail=f"{type(e).__name__}: {e}"[:300])
            backoff = min(60.0, backoff * 2)
        store.flush()
        if not stop.is_set():
            await asyncio.sleep(backoff)
    flush_task.cancel()
    store.flush()
    _log(log_path, "stopped")


def run(store: RawStore, key: str, work_dir: str | Path, network: str = "solana") -> None:
    asyncio.run(_run(store, key, Path(work_dir), network))
