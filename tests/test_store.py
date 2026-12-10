import json

import pyarrow.parquet as pq

from longtail.store import RawStore, build_manifest, iter_parts, read_rows, sha256_hex, verify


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
