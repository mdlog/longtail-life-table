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


def _scrub(text: str, key: str) -> str:
    return text.replace(key, "<redacted>") if key else text


async def _session(store: RawStore, key: str, network: str, log_path: Path, stop: asyncio.Event, url: str, auth: str, on_frame=None) -> int:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    frames = 0
    if auth == "header":
        target, headers = url, {"x-cg-pro-api-key": key}
    else:  # documented primary method: key in the query string (never stored or logged)
        target, headers = f"{url}?x_cg_pro_api_key={key}", {}
    async with connect(
        target,
        additional_headers=headers,
        ping_interval=None,  # the server pings every 10 s; the library answers with pongs
        max_size=2**22,
    ) as ws:
        _log(log_path, "connected", auth=auth)
        for frame in subscribe_frames([network]):
            await ws.send(frame)
        while not stop.is_set():
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=120.0)
            except asyncio.TimeoutError:
                # Solana lists a new token every couple of seconds; two silent minutes means a dead link.
                _log(log_path, "silent_timeout", frames=frames)
                return frames
            except ConnectionClosed as e:
                # Deployments and reboots on the server side close the socket; that is routine.
                _log(log_path, "closed_by_server", code=getattr(e.rcvd, "code", None), frames=frames)
                return frames
            body = msg.encode() if isinstance(msg, str) else bytes(msg)
            store.append(
                source="coingecko-ws",
                kind="onchain_new_token",
                method="WS",
                url=url,
                params={"channel": "OnchainNewToken", "network_ids": [network]},
                status=200,
                body=body,
            )
            frames += 1
            if on_frame is not None:
                on_frame()
    return frames


async def _run(store: RawStore, key: str, work: Path, network: str, url: str = WS_URL, on_frame=None, max_sessions: int | None = None) -> None:
    work.mkdir(parents=True, exist_ok=True)
    log_path = work / "connection_log.jsonl"
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass

    async def flusher():
        while not stop.is_set():
            await asyncio.sleep(30)
            store.flush()

    flush_task = asyncio.create_task(flusher())
    backoff = 1.0
    auth = "header"
    sessions = 0
    while not stop.is_set() and (max_sessions is None or sessions < max_sessions):
        sessions += 1
        try:
            frames = await _session(store, key, network, log_path, stop, url, auth, on_frame)
            _log(log_path, "disconnected", frames=frames)
            backoff = 1.0 if frames else min(60.0, backoff * 2)
        except Exception as e:
            detail = _scrub(f"{type(e).__name__}: {e}", key)[:300]
            _log(log_path, "error", detail=detail, auth=auth)
            # If the handshake is refused with the key in a header, try the query-string form.
            if auth == "header" and type(e).__name__ in ("InvalidStatus", "InvalidStatusCode", "InvalidHandshake"):
                auth = "query"
            backoff = min(60.0, backoff * 2)
        store.flush()
        if not stop.is_set() and (max_sessions is None or sessions < max_sessions):
            await asyncio.sleep(backoff)
    flush_task.cancel()
    store.flush()
    _log(log_path, "stopped")


def run(store: RawStore, key: str, work_dir: str | Path, network: str = "solana", on_frame=None) -> None:
    asyncio.run(_run(store, key, Path(work_dir), network, on_frame=on_frame))
