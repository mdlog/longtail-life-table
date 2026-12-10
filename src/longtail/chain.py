"""Solana RPC access for the checks. Never used to produce a published number.

Check 6a counts token creations on-chain and compares the count with what
CoinGecko lists for the same hours.

How pump.fun creations are counted, from pump.fun's own interface definition
(github.com/pump-fun/pump-public-docs, idl/pump.json):

* program id `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`
* the `create` and `create_v2` instructions are the only ones that take the
  `mint_authority` account, a fixed address derived from the seed
  "mint-authority".

So every successful transaction that references that address is a token
creation, and `getSignaturesForAddress` on it lists creations without reading
the millions of trades the program also processes.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass

import httpx

from .store import RawStore, utcnow

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMP_MINT_AUTHORITY_SEED = b"mint-authority"
DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
MAX_TX_VERSION = 1  # the cluster now produces version-1 transactions; 0 makes the node refuse them


def pump_mint_authority() -> str:
    from solders.pubkey import Pubkey

    pda, _ = Pubkey.find_program_address([PUMP_MINT_AUTHORITY_SEED], Pubkey.from_string(PUMP_PROGRAM))
    return str(pda)


class RpcError(RuntimeError):
    pass


class Rpc:
    def __init__(self, store: RawStore | None = None, url: str | None = None, per_second: float = 2.0, sleep=time.sleep, client: httpx.Client | None = None):
        self.url = url or os.environ.get("SOLANA_RPC_URL") or DEFAULT_RPC
        self.store = store
        self._interval = 1.0 / per_second
        self._next = 0.0
        self._sleep = sleep
        self._pace = threading.Lock()
        self._client = client or httpx.Client(timeout=httpx.Timeout(40.0, connect=10.0))
        # The host is stored for provenance; a provider key in the path or query is not.
        self._public_url = self.url.split("?")[0].rstrip("/")
        if self._public_url.count("/") > 2:
            self._public_url = "/".join(self._public_url.split("/")[:3]) + "/<redacted>"

    def call(self, method: str, params: list, *, kind: str | None = None, max_retries: int = 6, meta: dict | None = None):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        throttled = 0
        attempt = -1
        while True:
            attempt += 1
            with self._pace:                      # one slot per call, whichever thread asks
                now = time.monotonic()
                wait = max(0.0, self._next - now)
                self._next = max(now, self._next) + self._interval
            if wait:
                self._sleep(wait)
            started = time.monotonic()
            retry_after = None
            try:
                r = self._client.post(self.url, json=payload)
                status, body = r.status_code, r.content
                retry_after = r.headers.get("retry-after")
            except httpx.HTTPError as e:
                status, body = 0, json.dumps({"transport_error": type(e).__name__}).encode()
            if self.store is not None:
                self.store.append(
                    source="solana-rpc",
                    kind=kind or method,
                    method="POST",
                    url=self._public_url,
                    params={"method": method, "params": params},
                    status=status,
                    body=body,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    fetched_at=utcnow(),
                    meta={**(meta or {}), "attempt": attempt},
                )
            if status == 200:
                d = json.loads(body)
                if "error" not in d:
                    return d["result"]
                code = d["error"].get("code")
                # Only "node is behind / unhealthy" is worth retrying. Everything else
                # (skipped slot, block not available, bad parameter) is an answer: the
                # caller handles it.
                if code not in (-32005, -32016) or attempt >= max_retries:
                    raise RpcError(json.dumps(d["error"]))
            elif status == 429:
                # The node asks for a slower pace: wait as long as it says, and keep that slower pace
                # for the rest of the run. A throttled call is not an answer, so it is asked again.
                throttled += 1
                if throttled > 40:
                    raise RpcError("HTTP 429")
                with self._pace:
                    self._interval = min(self._interval * 1.15, 4.0)
                try:
                    wait = float(retry_after) if retry_after else 0.0
                except ValueError:
                    wait = 0.0
                self._sleep(max(wait, min(60.0, 2.0 * 2 ** min(throttled, 5))))
                attempt -= 1
                continue
            elif attempt >= max_retries:
                raise RpcError(f"HTTP {status}")
            self._sleep(min(30.0, 1.5 * 2**attempt))

    # -- helpers ---------------------------------------------------------

    def block_time(self, slot: int) -> int | None:
        """Unix time of a slot, or None if the slot was skipped or is not available."""
        try:
            return self.call("getBlockTime", [slot])
        except RpcError:
            return None

    def slot_at_or_after(self, ts: int) -> int:
        """First slot whose block time is >= ts (binary search over block times)."""
        hi = self.call("getSlot", [{"commitment": "finalized"}])
        hi_time = self._time_near(hi, -1)
        if ts > hi_time[1]:
            raise RpcError("timestamp is in the future")
        # Slots tick roughly every 0.4 s: start from an estimate and bracket it.
        lo = max(0, hi - int((hi_time[1] - ts) / 0.35) - 5000)
        lo_slot, lo_t = self._time_near(lo, +1)
        while lo_t >= ts:
            lo = max(0, lo - 200_000)
            lo_slot, lo_t = self._time_near(lo, +1)
        lo, hi = lo_slot, hi_time[0]
        while hi - lo > 1:
            mid = (lo + hi) // 2
            m_slot, m_t = self._time_near(mid, +1)
            if m_slot >= hi:          # only skipped slots between mid and hi
                hi = mid
                continue
            if m_t >= ts:
                hi = m_slot
            else:
                lo = m_slot
        return hi

    def _time_near(self, slot: int, step: int) -> tuple[int, int]:
        for k in range(0, 400):
            t = self.block_time(slot + step * k)
            if t is not None:
                return slot + step * k, t
        raise RpcError(f"no block time near slot {slot}")

    def signature_in_slot(self, slot: int) -> tuple[int, str]:
        """Any transaction signature from the first produced block at or after `slot`."""
        for k in range(0, 400):
            try:
                b = self.call(
                    "getBlock",
                    [slot + k, {"transactionDetails": "signatures", "rewards": False, "maxSupportedTransactionVersion": MAX_TX_VERSION}],
                    kind="getBlock_signatures",
                )
            except RpcError:
                continue
            if b and b.get("signatures"):
                return slot + k, b["signatures"][0]
        raise RpcError(f"no block with transactions near slot {slot}")


@dataclass
class WindowCount:
    address: str
    start: int
    end: int
    succeeded: int
    failed: int
    pages: int
    signatures: list[str]


def count_signatures(rpc: Rpc, address: str, start: int, end: int, page_limit: int = 400) -> WindowCount:
    """Transactions referencing `address` with block time in [start, end).

    Pages backwards from a block just after `end` until block times fall
    below `start`. Failed transactions are counted separately and never as
    creations.
    """
    anchor_slot = rpc.slot_at_or_after(end)
    _, before = rpc.signature_in_slot(anchor_slot)
    ok: list[str] = []
    failed = 0
    pages = 0
    while pages < page_limit:
        batch = rpc.call(
            "getSignaturesForAddress",
            [address, {"before": before, "limit": 1000, "commitment": "finalized"}],
        )
        pages += 1
        if not batch:
            break
        done = False
        for s in batch:
            t = s.get("blockTime")
            if t is None or t >= end:
                continue
            if t < start:
                done = True
                break
            if s.get("err") is None:
                ok.append(s["signature"])
            else:
                failed += 1
        before = batch[-1]["signature"]
        if done or len(batch) < 1000:
            break
    return WindowCount(address, start, end, len(ok), failed, pages, ok)


CREATION_PAGE_KIND = "pump_creations_page"
CREATION_TX_KIND = "pump_creation_tx"


def list_creation_pages(rpc: Rpc, start: int, end: int, *, run: str = "0", resume: dict | None = None, on_page=None, page_limit: int = 20_000) -> dict:
    """Store every page of the mint authority's signatures from `end` back to `start`.

    This is the launch list for pump.fun taken from the chain itself: the mint
    authority signs nothing but token creation. Pages are stored as fetched,
    tagged with the window and their position, so the builder can check that
    the window is covered from end to end without calling the node again.
    `resume` continues an interrupted listing from its last stored page.
    """
    address = pump_mint_authority()
    if resume:
        before, page, anchor_time = resume["before"], resume["page"], resume["anchor_time"]
    else:
        anchor_slot = rpc.slot_at_or_after(end)
        anchor_slot, before = rpc.signature_in_slot(anchor_slot)
        anchor_time = rpc.block_time(anchor_slot)
        page = 0
    done = False
    while page < page_limit and not done:
        batch = rpc.call(
            "getSignaturesForAddress",
            [address, {"before": before, "limit": 1000, "commitment": "finalized"}],
            kind=CREATION_PAGE_KIND,
            meta={"stage": "created", "window": [start, end], "run": run, "page": page, "anchor_time": anchor_time},
        )
        page += 1
        # Only an empty page ends the address's history: a node may return a short page with more behind it.
        if batch:
            times = [x["blockTime"] for x in batch if x.get("blockTime") is not None]
            before = batch[-1]["signature"]
            done = bool(times) and min(times) < start
        else:
            done = True
        if on_page:
            on_page({"before": before, "page": page, "anchor_time": anchor_time, "done": done, "run": run})
    return {"pages": page, "complete": done, "anchor_time": anchor_time}


def creation_tx(rpc: Rpc, signature: str) -> dict | None:
    """One creation transaction, stored for the builder."""
    return rpc.call(
        "getTransaction",
        [signature, {"encoding": "json", "maxSupportedTransactionVersion": MAX_TX_VERSION, "commitment": "finalized"}],
        kind=CREATION_TX_KIND,
        meta={"stage": "created", "signature": signature},
    )


# -- reading a creation transaction ---------------------------------------

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
PUMP_CREATE_DISCRIMINATORS = {
    bytes.fromhex("181ec828051c0777"): "create",
    bytes.fromhex("d6904cec5f8b31b4"): "create_v2",
}


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        n = n * 58 + _B58.index(ch)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * (len(s) - len(s.lstrip("1"))) + body


def pump_creations_in_tx(tx: dict) -> list[dict]:
    """Every pump.fun create / create_v2 instruction in a transaction, top-level or inner.

    Returns the instruction name, the new mint and its bonding curve, read from
    the account positions given in pump.fun's interface definition
    (account 0 = mint, account 2 = bonding_curve).
    """
    msg = tx["transaction"]["message"]
    keys = list(msg["accountKeys"])
    loaded = (tx.get("meta") or {}).get("loadedAddresses") or {}
    keys += loaded.get("writable", []) + loaded.get("readonly", [])
    instructions = list(msg["instructions"])
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        instructions += inner["instructions"]
    found = []
    for ix in instructions:
        if keys[ix["programIdIndex"]] != PUMP_PROGRAM:
            continue
        name = PUMP_CREATE_DISCRIMINATORS.get(b58decode(ix["data"])[:8])
        if name:
            found.append({"instruction": name, "mint": keys[ix["accounts"][0]], "bonding_curve": keys[ix["accounts"][2]]})
    return found


def get_transaction(rpc: Rpc, signature: str) -> dict | None:
    return rpc.call(
        "getTransaction",
        [signature, {"encoding": "json", "maxSupportedTransactionVersion": MAX_TX_VERSION, "commitment": "finalized"}],
    )
