"""Append-only raw store.

Every response is kept byte-for-byte as received, next to its SHA-256, in
Parquet part files that are written once and never touched again. Everything
published is derived from these rows, so any number can be traced back to the
exact bytes the API returned.

Layout::

    <root>/source=<source>/kind=<kind>/dt=<YYYY-MM-DD>/part-<utc>-<id>.parquet
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import pyarrow as pa
import pyarrow.parquet as pq

SCHEMA = pa.schema(
    [
        ("call_id", pa.string()),
        ("fetched_at", pa.timestamp("us", tz="UTC")),
        ("source", pa.string()),
        ("kind", pa.string()),
        ("method", pa.string()),
        ("url", pa.string()),
        ("params", pa.string()),
        ("status", pa.int32()),
        ("elapsed_ms", pa.int32()),
        ("body", pa.binary()),
        ("body_sha256", pa.string()),
        ("body_bytes", pa.int64()),
        ("meta", pa.string()),
    ]
)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class RawRef:
    """Pointer from a derived number back to the raw row it came from."""

    call_id: str
    body_sha256: str


def _write_whole_or_absent(table: pa.Table, tmp: Path, final: Path) -> None:
    """Write a part so that after a crash it is either whole or absent.

    A rename alone is not enough: the file system can record the new name before
    the contents have left memory, and a power cut in between leaves the final
    name on an empty file (this happened on 12 Dec 2026). So the contents are
    forced to disk before the rename, and the directory entry after it.
    """
    with open(tmp, "wb") as f:
        pq.write_table(table, f, compression="zstd", compression_level=9)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, final)
    d = os.open(final.parent, os.O_RDONLY)
    try:
        os.fsync(d)
    finally:
        os.close(d)


class RawStore:
    """Buffers rows in memory and flushes them as new, immutable part files."""

    def __init__(self, root: str | Path, flush_rows: int = 200, flush_seconds: float = 120.0):
        self.root = Path(root)
        self.flush_rows = flush_rows
        self.flush_seconds = flush_seconds
        self._rows: list[dict] = []
        self._waiting: list = []
        self._lock = threading.Lock()
        self._writing = threading.Lock()
        self._last_flush = time.monotonic()

    def append(
        self,
        *,
        source: str,
        kind: str,
        method: str,
        url: str,
        params: dict | None,
        status: int,
        body: bytes,
        elapsed_ms: int = 0,
        fetched_at: datetime | None = None,
        meta: dict | None = None,
    ) -> RawRef:
        if not isinstance(body, (bytes, bytearray)):
            raise TypeError("body must be the raw bytes as received")
        body = bytes(body)
        row = {
            "call_id": uuid.uuid4().hex,
            "fetched_at": fetched_at or utcnow(),
            "source": source,
            "kind": kind,
            "method": method,
            "url": url,
            "params": json.dumps(params or {}, sort_keys=True, separators=(",", ":")),
            "status": int(status),
            "elapsed_ms": int(elapsed_ms),
            "body": body,
            "body_sha256": sha256_hex(body),
            "body_bytes": len(body),
            "meta": json.dumps(meta or {}, sort_keys=True, separators=(",", ":")),
        }
        with self._lock:
            self._rows.append(row)
            due = (
                len(self._rows) >= self.flush_rows
                or time.monotonic() - self._last_flush >= self.flush_seconds
            )
        if due:
            self.flush()
        return RawRef(row["call_id"], row["body_sha256"])

    def when_stored(self, done) -> None:
        """Call `done()` once every row appended so far is in a part file on disk.

        For whoever keeps a list of finished work. Written to before the store,
        such a list would name work whose responses a stopped run never kept, and
        the next run would skip it. (On 12 Dec 2026 a power cut did exactly that.)
        """
        with self._lock:
            self._waiting.append(done)

    def flush(self) -> list[Path]:
        # One flush at a time, so the rows a waiting caller appended are on disk, in this
        # flush or an earlier one, before it is told so.
        with self._writing:
            with self._lock:
                rows, self._rows = self._rows, []
                waiting, self._waiting = self._waiting, []
                self._last_flush = time.monotonic()
            groups: dict[tuple[str, str, str], list[dict]] = {}
            for r in rows:
                key = (r["source"], r["kind"], r["fetched_at"].astimezone(timezone.utc).strftime("%Y-%m-%d"))
                groups.setdefault(key, []).append(r)
            written = []
            for (source, kind, dt), grp in groups.items():
                d = self.root / f"source={source}" / f"kind={kind}" / f"dt={dt}"
                d.mkdir(parents=True, exist_ok=True)
                stamp = utcnow().strftime("%Y%m%dT%H%M%S%f")
                final = d / f"part-{stamp}-{uuid.uuid4().hex[:8]}.parquet"
                tmp = final.with_suffix(".parquet.tmp")
                table = pa.Table.from_pylist(grp, schema=SCHEMA)
                _write_whole_or_absent(table, tmp, final)
                written.append(final)
            for done in waiting:
                done()
            return written

    def close(self) -> None:
        self.flush()

    def __enter__(self) -> "RawStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def iter_parts(root: str | Path, source: str | None = None, kind: str | None = None) -> Iterator[Path]:
    root = Path(root)
    if not root.exists():
        return
    for p in sorted(root.rglob("part-*.parquet")):
        parts = {seg.split("=", 1)[0]: seg.split("=", 1)[1] for seg in p.relative_to(root).parts[:-1] if "=" in seg}
        if source is not None and parts.get("source") != source:
            continue
        if kind is not None and parts.get("kind") != kind:
            continue
        yield p


def unreadable_parts(root: str | Path) -> list[Path]:
    """Part files that cannot be opened as Parquet (empty or cut short). Reads footers only."""
    bad = []
    for p in iter_parts(root):
        try:
            pq.ParquetFile(p).metadata
        except Exception:
            bad.append(p)
    return bad


def read_rows(
    root: str | Path,
    source: str | None = None,
    kind: str | None = None,
    columns: list[str] | None = None,
) -> pa.Table:
    tables = [pq.read_table(p, columns=columns) for p in iter_parts(root, source, kind)]
    if not tables:
        schema = SCHEMA if columns is None else pa.schema([SCHEMA.field(c) for c in columns])
        return schema.empty_table()
    return pa.concat_tables(tables)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(root: str | Path) -> list[dict]:
    """One entry per part file: path, file hash, row count and time range."""
    root = Path(root)
    out = []
    for p in iter_parts(root):
        t = pq.read_table(p, columns=["fetched_at", "body_bytes"])
        ts = t.column("fetched_at").to_pylist()
        out.append(
            {
                "path": p.relative_to(root).as_posix(),
                "sha256": file_sha256(p),
                "rows": t.num_rows,
                "body_bytes": int(sum(t.column("body_bytes").to_pylist())),
                "first_fetched_at": min(ts).isoformat(),
                "last_fetched_at": max(ts).isoformat(),
            }
        )
    return out


def verify(root: str | Path, manifest: list[dict] | None = None) -> dict:
    """Re-hash every stored body, and every part file if a manifest is given.

    Returns counts and the list of problems. An empty problem list means the
    store is exactly what was recorded.
    """
    root = Path(root)
    problems: list[str] = []
    rows = 0
    files = 0
    for p in iter_parts(root):
        files += 1
        t = pq.read_table(p, columns=["call_id", "body", "body_sha256", "body_bytes"])
        for call_id, body, digest, n in zip(*(t.column(c).to_pylist() for c in t.column_names)):
            rows += 1
            if sha256_hex(body) != digest or len(body) != n:
                problems.append(f"{p.relative_to(root)}: body hash mismatch for call {call_id}")
    if manifest is not None:
        on_disk = {p.relative_to(root).as_posix() for p in iter_parts(root)}
        listed = {m["path"] for m in manifest}
        for missing in sorted(listed - on_disk):
            problems.append(f"{missing}: listed in manifest but missing on disk")
        for m in manifest:
            if m["path"] in on_disk and file_sha256(root / m["path"]) != m["sha256"]:
                problems.append(f"{m['path']}: file hash differs from manifest")
    return {"files": files, "rows": rows, "problems": problems}
