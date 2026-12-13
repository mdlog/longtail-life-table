import json

import pyarrow.parquet as pq

from longtail.store import RawStore, build_manifest, iter_parts, read_rows, sha256_hex, unreadable_parts, verify


def _put(store, body: bytes, kind="k"):
    return store.append(source="s", kind=kind, method="GET", url="https://x/y", params={"b": 1, "a": 2}, status=200, body=body)


def test_body_is_stored_byte_for_byte(tmp_path):
    body = b'{"data": [1, 2,   3],\n "odd":"\xc3\xa9 spacing kept"}'
    with RawStore(tmp_path) as store:
        ref = _put(store, body)
    t = read_rows(tmp_path)
    assert t.num_rows == 1
    assert t.column("body")[0].as_py() == body
    assert t.column("body_sha256")[0].as_py() == sha256_hex(body) == ref.body_sha256
    assert t.column("params")[0].as_py() == '{"a":2,"b":1}'


def test_flush_never_rewrites_existing_parts(tmp_path):
    store = RawStore(tmp_path)
    _put(store, b"one")
    store.flush()
    first = list(iter_parts(tmp_path))
    before = [(p, p.read_bytes()) for p in first]
    _put(store, b"two")
    store.flush()
    assert len(list(iter_parts(tmp_path))) == 2
    for p, content in before:
        assert p.read_bytes() == content


def test_a_part_is_forced_to_disk_before_it_gets_its_name(tmp_path, monkeypatch):
    """A power cut on 12 Dec 2026 left three part files with their final names and no bytes.

    The file was renamed into place while its contents were still in memory, and
    the file system had recorded the rename but not yet the data. So the order
    must be: write, force the file to disk, rename, force the directory to disk.
    """
    import os
    import stat

    from longtail import store as store_module

    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        events.append("fsync directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "fsync file")
        return real_fsync(fd)

    def replace(src, dst):
        events.append("rename")
        return real_replace(src, dst)

    monkeypatch.setattr(store_module.os, "fsync", fsync)
    monkeypatch.setattr(store_module.os, "replace", replace)
    store = RawStore(tmp_path)
    _put(store, b"one")
    store.flush()
    assert events == ["fsync file", "rename", "fsync directory"]
    assert read_rows(tmp_path).num_rows == 1


def test_a_task_is_called_finished_only_after_its_rows_are_on_disk(tmp_path):
    """Whoever keeps a list of finished work must not write to it before the store has: a run
    stopped in between would skip the work for ever. `when_stored` is how they wait."""
    store = RawStore(tmp_path, flush_rows=1000)
    seen = []
    _put(store, b"one")
    store.when_stored(lambda: seen.append(len(list(iter_parts(tmp_path)))))
    assert seen == []                       # the row is still in memory
    store.flush()
    assert seen == [1]                      # called once, after the part file exists
    store.flush()
    assert seen == [1]


def test_unreadable_parts_are_named(tmp_path):
    with RawStore(tmp_path) as store:
        _put(store, b"kept")
    good = next(iter_parts(tmp_path))
    empty = good.with_name("part-20261212T051700500637-70e6800e.parquet")
    empty.write_bytes(b"")
    assert unreadable_parts(tmp_path) == [empty]


def test_rows_flush_automatically_at_threshold(tmp_path):
    store = RawStore(tmp_path, flush_rows=3)
    for i in range(7):
        _put(store, str(i).encode())
    assert read_rows(tmp_path).num_rows == 6  # two full flushes, one row still buffered
    store.close()
    assert read_rows(tmp_path).num_rows == 7


def test_verify_passes_on_clean_store_and_catches_tampering(tmp_path):
    with RawStore(tmp_path) as store:
        _put(store, b"alpha", kind="a")
        _put(store, b"beta", kind="b")
    manifest = build_manifest(tmp_path)
    assert verify(tmp_path, manifest)["problems"] == []

    # Rewrite one part with a changed body but the old hash: both checks must fire.
    victim = next(iter_parts(tmp_path, kind="a"))
    rows = pq.read_table(victim).to_pylist()
    rows[0]["body"] = b"ALPHA"
    import pyarrow as pa
    from longtail.store import SCHEMA

    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), victim)
    res = verify(tmp_path, manifest)
    assert any("body hash mismatch" in p for p in res["problems"])
    assert any("file hash differs" in p for p in res["problems"])


def test_verify_reports_missing_part(tmp_path):
    with RawStore(tmp_path) as store:
        _put(store, b"x")
    manifest = build_manifest(tmp_path)
    next(iter_parts(tmp_path)).unlink()
    assert any("missing on disk" in p for p in verify(tmp_path, manifest)["problems"])


def test_manifest_is_json_serialisable(tmp_path):
    with RawStore(tmp_path) as store:
        _put(store, b"x")
    m = build_manifest(tmp_path)
    assert json.loads(json.dumps(m))[0]["rows"] == 1
