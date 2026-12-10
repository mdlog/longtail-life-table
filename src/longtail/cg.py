"""CoinGecko API client.

Three jobs beyond making the request:

* keep to the rate limit and to a hard call budget,
* store every response unchanged in the raw store before anything reads it,
* keep the API key out of everything that is stored or logged (it travels only
  in a request header).

Endpoint behaviour is taken from the published OpenAPI spec
(docs.coingecko.com/openapi-specs/pro-api.json).
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .store import RawRef, RawStore, utcnow

PRO_BASE = "https://pro-api.coingecko.com/api/v3"
PUBLIC_BASE = "https://api.coingecko.com/api/v3"


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    """Counts credits (one per HTTP 200, as the API bills) and stops at a cap.

    The count is kept on disk so that it survives restarts and is shared by
    every process that uses the same file.
    """

    def __init__(self, path: str | Path, cap: int):
        self.path = Path(path)
        self.cap = int(cap)
        self._lock = threading.Lock()
        self._state = {"credits": 0.0, "calls": 0, "by_kind": {}}
        if self.path.exists():
            self._state.update(json.loads(self.path.read_text()))

    @property
    def credits(self) -> float:
        return float(self._state["credits"])

    def check(self) -> None:
        if self.credits >= self.cap:
            raise BudgetExceeded(f"call budget reached: {self.credits:.0f} of {self.cap}")

    def record(self, kind: str, status: int, credits: float = 1.0) -> None:
        with self._lock:
            self._state["calls"] += 1
            k = self._state["by_kind"].setdefault(kind, {"calls": 0, "credits": 0.0})
            k["calls"] += 1
            if status == 200:
                self._state["credits"] += credits
                k["credits"] += credits
            tmp = self.path.with_suffix(".tmp")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(self._state, indent=1, sort_keys=True))
            os.replace(tmp, self.path)


class RateLimiter:
    """Spaces calls evenly so a burst can never exceed the per-minute limit."""

    def __init__(self, per_minute: float, clock=time.monotonic, sleep=time.sleep):
        self.interval = 60.0 / per_minute
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            self._sleep(start - now)


@dataclass
class Response:
    status: int
    body: bytes
    ref: RawRef
    headers: dict[str, str]

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def ok(self) -> bool:
        return self.status == 200


def load_env_file(path: str | Path = ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines, existing environment wins."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if v and k.strip() not in os.environ:
            os.environ[k.strip()] = v


class CoinGecko:
    def __init__(
        self,
        store: RawStore,
        *,
        api_key: str | None = None,
        demo_key: str | None = None,
        per_minute: float | None = None,
        budget: Budget | None = None,
        client: httpx.Client | None = None,
        sleep=time.sleep,
    ):
        self.store = store
        self.budget = budget
        self._sleep = sleep
        if api_key:
            self.base, self.tier = PRO_BASE, "pro"
            headers = {"x-cg-pro-api-key": api_key}
            default_rpm = 450.0  # plan limit is 500/min; leave headroom
        elif demo_key:
            self.base, self.tier = PUBLIC_BASE, "demo"
            headers = {"x-cg-demo-api-key": demo_key}
            default_rpm = 90.0  # plan limit is 100/min
        else:
            self.base, self.tier = PUBLIC_BASE, "keyless"
            headers = {}
            default_rpm = 4.0  # measured: the 429 arrives after about five calls a minute
        self.limiter = RateLimiter(per_minute or default_rpm, sleep=sleep)
        self._client = client or httpx.Client(
            headers={"accept": "application/json", "user-agent": "longtail-research/0.1", **headers},
            timeout=httpx.Timeout(30.0, connect=10.0),
        )

    @classmethod
    def from_env(cls, store: RawStore, **kw) -> "CoinGecko":
        load_env_file()
        return cls(
            store,
            api_key=os.environ.get("COINGECKO_API_KEY") or None,
            demo_key=os.environ.get("COINGECKO_DEMO_API_KEY") or None,
            **kw,
        )

    def get(
        self,
        path: str,
        params: dict | None = None,
        *,
        kind: str,
        meta: dict | None = None,
        max_retries: int = 5,
    ) -> Response:
        """GET one endpoint. Every attempt, failed or not, lands in the raw store."""
        url = self.base + path
        attempt = 0
        while True:
            if self.budget is not None:
                self.budget.check()
            self.limiter.wait()
            started = time.monotonic()
            fetched_at = utcnow()
            try:
                r = self._client.get(url, params=params)
                status, body, headers = r.status_code, r.content, dict(r.headers)
            except httpx.HTTPError as e:
                status, headers = 0, {}
                body = json.dumps({"transport_error": type(e).__name__, "detail": str(e)[:300]}).encode()
            elapsed_ms = int((time.monotonic() - started) * 1000)
            ref = self.store.append(
                source=f"coingecko-{self.tier}",
                kind=kind,
                method="GET",
                url=url,
                params=params,
                status=status,
                body=body,
                elapsed_ms=elapsed_ms,
                fetched_at=fetched_at,
                meta={**(meta or {}), "attempt": attempt},
            )
            if self.budget is not None:
                self.budget.record(kind, status)
            if status == 200 or attempt >= max_retries:
                return Response(status, body, ref, headers)
            if status == 429:
                wait = float(headers.get("retry-after", 60)) + 1.0
            elif status == 0 or status >= 500:
                wait = min(60.0, 2.0 ** attempt)
            else:
                return Response(status, body, ref, headers)  # 4xx: retrying will not help
            self._sleep(wait)
            attempt += 1

    def close(self) -> None:
        self._client.close()
