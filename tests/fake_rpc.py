"""A Solana node that knows one address: the pump.fun mint authority.

Slots tick twice a second and every seventh one is skipped, signatures page
newest first with `before`, and a creation transaction carries the create
instruction with the mint at account 0 and the curve at account 2.
"""

from __future__ import annotations

import json

import httpx

from longtail.chain import PUMP_PROGRAM

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
CREATE = bytes.fromhex("181ec828051c0777")


def b58encode(b: bytes) -> str:
    n, out = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\x00"))) + out


class FakeNode:
    def __init__(self, creations: list[dict], now: float, page_size: int = 1000):
        """creations: {"t", "signature", "mint", "curve", "err"} for every transaction the mint authority signed."""
        self.t_zero = int(min(c["t"] for c in creations)) - 5000
        self.last_slot = self.slot_of(now)
        self.txs = sorted(({**c, "slot": self.slot_of(c["t"])} for c in creations), key=lambda c: (-c["slot"], c["signature"]))
        for c in self.txs:
            while c["slot"] % 7 == 0:                 # nothing lands in a skipped slot
                c["slot"] += 1
        self.txs.sort(key=lambda c: (-c["slot"], c["signature"]))
        self.by_sig = {c["signature"]: i for i, c in enumerate(self.txs)}
        self.page_size, self.calls = page_size, []
        self.curve_activity: dict[str, int] = {}      # curve -> successful transactions after its creation

    def slot_of(self, t: float) -> int:
        return int((t - self.t_zero) * 2)

    def time_of(self, slot: int) -> int:
        return self.t_zero + slot // 2

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        req = json.loads(request.content)
        method, params = req["method"], req["params"]
        self.calls.append(method)
        try:
            result = getattr(self, method)(*params)
        except LookupError as e:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32009, "message": str(e)}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    def getSlot(self, _cfg=None):
        return self.last_slot

    def getBlockTime(self, slot):
        if slot % 7 == 0 or slot > self.last_slot or slot < 0:
            raise LookupError(f"Slot {slot} was skipped")
        return self.time_of(slot)

    def getBlock(self, slot, _cfg=None):
        self.getBlockTime(slot)
        return {"signatures": [f"blk{slot}"]}

    def getSignaturesForAddress(self, address, cfg):
        made = next((c for c in self.txs if c["curve"] == address), None)
        if made is not None:                            # a curve: its creation, then whatever traded on it
            later = [{"signature": f"{address}tx{i}", "slot": made["slot"] + 2 * (i + 1), "blockTime": self.time_of(made["slot"]) + i + 1, "err": None}
                     for i in range(self.curve_activity.get(address, 0))]
            return list(reversed(later)) + [{"signature": made["signature"], "slot": made["slot"], "blockTime": self.time_of(made["slot"]), "err": made.get("err")}]
        before, limit = cfg["before"], min(cfg.get("limit", 1000), self.page_size)
        if before.startswith("blk"):
            slot = int(before[3:])
            start = next((i for i, c in enumerate(self.txs) if c["slot"] < slot), len(self.txs))
        else:
            start = self.by_sig[before] + 1
        return [
            {"signature": c["signature"], "slot": c["slot"], "blockTime": self.time_of(c["slot"]), "err": c.get("err")}
            for c in self.txs[start:start + limit]
        ]

    def getTransaction(self, signature, _cfg=None):
        if signature not in self.by_sig:
            return None
        c = self.txs[self.by_sig[signature]]
        keys = [c["mint"], "Payer1111", c["curve"], PUMP_PROGRAM]
        instructions = [] if c.get("no_create") else [{"programIdIndex": 3, "accounts": [0, 1, 2], "data": b58encode(CREATE + b"name")}]
        return {
            "slot": c["slot"], "blockTime": self.time_of(c["slot"]),
            "meta": {"err": c.get("err"), "innerInstructions": [], "loadedAddresses": {"writable": [], "readonly": []}},
            "transaction": {"signatures": [signature], "message": {"accountKeys": keys, "instructions": instructions}},
        }
