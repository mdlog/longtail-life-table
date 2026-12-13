"""A stand-in for the CoinGecko on-chain API, serving a synthetic universe with planted outcomes.

Responses follow the shapes in the published OpenAPI document: megafilter
(20 pools a page, filtered by pool age), tokens/multi, pools/multi, token
trades by time range with cursor paging, and pool liquidity events.

Two habits of the real API, found in the pilot pull, are copied here:
the deposit that opens a pool has no liquidity row (every other token whose
liquidity is later pulled), and a token's status can list only its launch
pool although it now trades elsewhere (one moved token in three).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np

from longtail.lifecycle import LP_ADD, LP_REMOVE, NEVER, SWAP, UNOBSERVED
from longtail.simulate import TRUTHS, W, draw_truth, synth_history

SOL = "So11111111111111111111111111111111111111112"
PRICE = 50.0
NOW = 1_800_000_000.0
# The simulated API keeps every pool for ever, and its clock is not the wall clock: lists recorded at any age count.
ANY_AGE = {"list_min_age_s": -1e12, "list_max_age_s": 1e12, "list_slice_s": {"pump-fun": 10 * 86_400.0, "meteora-dbc": 10 * 86_400.0, "raydium-launchlab": 10 * 86_400.0}}
PADS = (("pump-fun", TRUTHS[0]), ("meteora-dbc", TRUTHS[1]))


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_universe(n_per_pad: int, seed: int = 5, window_days: float = 40.0, pads=PADS) -> dict:
    rng = np.random.default_rng(seed)
    tokens = {}
    for pad, truth in pads:
        t_end, cause, followup = draw_truth(truth, n_per_pad, rng, window_days)
        for i in range(n_per_pad):
            events, observable = synth_history(float(t_end[i]), cause[i], float(followup[i]), rng)
            t0 = NOW - (float(followup[i]) + W)
            mint = f"{pad[:2].upper()}{len(pad)}mint{i:05d}"
            curve, amm = f"{mint}Curve", f"{mint}Amm"
            on_curve = cause[i] == NEVER
            pool, dex = (curve, pad) if on_curve else (amm, "pumpswap" if observable else "raydium")
            trades, lps = [], []
            for k, e in enumerate(events):
                units = e.dq_usd / PRICE
                if e.kind == SWAP:
                    buy = units > 0
                    trades.append({
                        "id": f"solana_{mint}_{k}", "type": "trade",
                        "attributes": {
                            "pool_address": pool, "pool_dex": dex, "tx_hash": f"sig{mint}{k}", "block_timestamp": iso(t0 + e.t),
                            "kind": "buy" if buy else "sell",
                            "from_token_address": SOL if buy else mint, "to_token_address": mint if buy else SOL,
                            "from_token_amount": repr(abs(units)) if buy else "1000.0", "to_token_amount": "1000.0" if buy else repr(abs(units)),
                            "price_from_in_usd": repr(PRICE) if buy else "0.00001", "price_to_in_usd": "0.00001" if buy else repr(PRICE),
                            "volume_in_usd": repr(abs(e.dq_usd)), "is_anomalous": False,
                        },
                    })
                elif not (k == 0 and e.kind == LP_ADD and i % 2 == 0):      # the opening deposit has no row
                    lps.append({
                        "id": f"solana_{mint}_lp{k}", "type": "liquidity_event",
                        "attributes": {
                            "tx_hash": f"lpsig{mint}{k}", "block_timestamp": iso(t0 + e.t), "kind": "add" if e.kind == LP_ADD else "remove",
                            "base_token_address": mint, "base_token_amount": "1000.0", "quote_token_address": SOL,
                            "quote_token_amount": repr(abs(units)), "base_token_price_in_usd": "0.00001", "quote_token_price_in_usd": repr(PRICE),
                        },
                    })
            tokens[mint] = {
                "mint": mint, "pad": pad, "t0": t0, "curve": curve, "amm": amm, "pool": pool, "dex": dex, "on_curve": on_curve,
                "trades": sorted(trades, key=lambda r: r["attributes"]["block_timestamp"], reverse=True), "lps": lps,
                "final_units": (events[-1].liq_after if events else 0.0) / PRICE,
                "events": events, "observable": observable, "cause": cause[i], "t_end": float(t_end[i]), "followup": float(followup[i]),
                "status_lists_launch_pool_only": not on_curve and i % 3 == 0,
            }
    return tokens


class FakeCoinGecko:
    """httpx transport handler. `page_cap` keeps pages small so cursor paging is exercised."""

    def __init__(self, tokens: dict, page_cap: int = 40):
        self.tokens, self.page_cap, self.calls = tokens, page_cap, []
        self.pools = {}
        self.unlisted = {}      # pools that never traded: answered by address, never in the pool list
        for t in tokens.values():
            self.pools[t["curve"]] = (t, t["pad"])
            if not t["on_curve"]:
                self.pools[t["amm"]] = (t, t["dex"])

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path.split("/api/v3")[1]
        self.calls.append(path)
        if path == "/onchain/pools/megafilter":
            return self._json(self.megafilter(q))
        parts = path.strip("/").split("/")
        if parts[3] == "tokens" and parts[4] == "multi":
            return self._json(self.multi(parts[5].split(",")))
        if parts[3] == "tokens" and parts[5:] == ["trades", "range"]:
            if parts[4] not in self.tokens:
                return httpx.Response(404, json={"errors": [{"status": "404", "title": "Not Found"}]})
            return self._json(self.page(self.trades(parts[4], float(q["from"]), float(q["to"])), q, int(q.get("per_page", 100))))
        if parts[3] == "pools" and parts[4] == "multi":
            return self._json(self.pools_multi(parts[5].split(",")))
        if parts[3] == "pools" and parts[5:] == ["liquidity_events"]:
            token, dex = self.pools[parts[4]]
            if dex != "pumpswap":
                return httpx.Response(404, json={"errors": [{"status": "404", "title": "Not Found"}]})
            return self._json(self.page(token["lps"], q, int(q.get("per_page", 50))))
        return httpx.Response(404, json={"error": path})

    @staticmethod
    def _json(obj) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(obj).encode(), headers={"content-type": "application/json"})

    def megafilter(self, q: dict) -> dict:
        lo, hi = NOW - float(q["pool_created_hour_max"]) * 3600, NOW - float(q["pool_created_hour_min"]) * 3600
        rows = [
            (t["t0"] if pool == t["curve"] else t["t0"] + 10, pool, t, dex)
            for pool, (t, dex) in self.pools.items()
            if dex == q["dexes"]
        ]
        rows = sorted((r for r in rows if lo <= r[0] <= hi), key=lambda r: (-r[0], r[1]))
        page = int(q.get("page", 1))
        return {"data": [
            {
                "id": f"solana_{pool}", "type": "pool",
                "attributes": {"address": pool, "name": "X / SOL", "pool_created_at": iso(created), "reserve_in_usd": "1355.0"},
                "relationships": {
                    "base_token": {"data": {"id": f"solana_{t['mint']}", "type": "token"}},
                    "quote_token": {"data": {"id": f"solana_{SOL}", "type": "token"}},
                    "dex": {"data": {"id": dex, "type": "dex"}},
                },
            }
            for created, pool, t, dex in rows[(page - 1) * 20: page * 20]
        ]}

    def multi(self, addresses: list[str]) -> dict:
        data, included = [], []
        for a in addresses:
            if a not in self.tokens:
                continue                               # the API leaves out a token it does not know
            t = self.tokens[a]
            last = max((r["attributes"]["block_timestamp"] for r in t["trades"]), default=None)
            attrs = {"address": a, "name": a, "symbol": a[:6], "last_trade_timestamp": str(int(datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp())) if last else None}
            # both sides of the pool, plus what a curve shows before anyone has bought: what the real field looks like
            attrs["total_reserve_in_usd"] = repr(2.0 * t["final_units"] * PRICE + 1800.0)
            if t["pad"] == "pump-fun" or not t["on_curve"]:
                attrs["launchpad_details"] = {
                    "graduation_percentage": 100.0 if not t["on_curve"] else 3.0, "completed": not t["on_curve"],
                    "completed_at": None if t["on_curve"] else iso(t["t0"] + 10).replace("Z", ".000Z"),
                    "migrated_destination_pool_address": None if t["on_curve"] else t["amm"],
                }
            pools = [t["curve"]] + ([] if t["on_curve"] or t["status_lists_launch_pool_only"] else [t["amm"]])
            data.append({"id": f"solana_{a}", "type": "token", "attributes": attrs, "relationships": {"top_pools": {"data": [{"id": f"solana_{p}", "type": "pool"} for p in pools]}}})
            for p in pools:
                included.append(self._pool(p))
        return {"data": data, "included": included}

    def _pool(self, p: str) -> dict:
        t, dex = self.pools[p] if p in self.pools else self.unlisted[p]
        return {
            "id": f"solana_{p}", "type": "pool",
            "attributes": {"address": p, "base_token_balance": "1000.0", "quote_token_balance": repr(t["final_units"] if p == t["pool"] else 0.0)},
            "relationships": {"base_token": {"data": {"id": f"solana_{t['mint']}", "type": "token"}}, "quote_token": {"data": {"id": f"solana_{SOL}", "type": "token"}}, "dex": {"data": {"id": dex, "type": "dex"}}},
        }

    def pools_multi(self, addresses: list[str]) -> dict:
        return {"data": [self._pool(p) for p in addresses if p in self.pools or p in self.unlisted]}      # an unknown address is left out

    def trades(self, token: str, lo: float, hi: float) -> list:
        return [r for r in self.tokens[token]["trades"] if lo <= datetime.fromisoformat(r["attributes"]["block_timestamp"].replace("Z", "+00:00")).timestamp() <= hi]

    def page(self, rows: list, q: dict, per_page: int) -> dict:
        size = min(per_page, self.page_cap)
        start = int(q.get("cursor", 0))
        nxt = start + size
        return {"data": rows[start:nxt], "meta": {"next_cursor": str(nxt) if nxt < len(rows) else None}}
