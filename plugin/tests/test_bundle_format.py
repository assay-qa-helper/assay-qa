import datetime as dt
import hashlib
import json
import tracemalloc
import uuid
import zipfile

import pytest

from assay.bundle.format import (
    FORMAT_VERSION,
    BundleReader,
    BundleWriter,
    decode_row,
    encode_row,
)

MiB = 1024 * 1024


def _manifest(**extra):
    m = {"format_version": FORMAT_VERSION, "schema_version": 26, "assay_version": "x",
         "created_at": "2026-12-09T10:00:00+00:00", "source_db_uid": "u", "projects": [],
         "counts": {}, "omitted_refs": {}, "blobs": {"count": 0, "bytes": 0}}
    m.update(extra)
    return m


def test_round_trip_rows_and_types(tmp_path):
    types = {"id": "uuid", "at": "timestamp with time zone", "doc": "jsonb", "n": "bigint",
             "ok": "boolean", "gone": "text", "day": "date"}
    row = {"id": uuid.uuid4(), "at": dt.datetime(2026, 12, 9, 10, 0, tzinfo=dt.timezone.utc),
           "doc": {"a": [1, 2], "b": None}, "n": 2**40, "ok": True, "gone": None,
           "day": dt.date(2026, 12, 9)}
    path = tmp_path / "b.assay"
    with BundleWriter(path) as w:
        with w.part("tables/things.jsonl") as f:
            f.write(encode_row(row))
            f.write(encode_row(row))
        w.finish(_manifest())
    r = BundleReader(path)
    got = [decode_row("things", x, types) for x in r.rows("things")]
    assert got == [row, row]
    assert r.manifest["parts"]["tables/things.jsonl"]["sha256"]
    assert r.verify_parts() == []


def test_encode_rejects_bytes():
    with pytest.raises(TypeError):
        encode_row({"b": b"x"})


def test_blob_streamed_and_hashed(tmp_path):
    chunk = b"abcdefghi" * (MiB // 9 + 1)
    data = (chunk * 9)[: 9 * MiB]
    sha = hashlib.sha256(data).hexdigest()
    path = tmp_path / "b.assay"
    with BundleWriter(path) as w:
        w.add_blob(sha, (data[i:i + MiB] for i in range(0, len(data), MiB)))
        w.finish(_manifest())
    r = BundleReader(path)
    with r.blob(sha) as f:
        assert f.read() == data
    part = r.manifest["parts"][f"blobs/{sha}"]
    assert part["sha256"] == sha and part["bytes"] == len(data)
    assert r.verify_parts() == []


def test_blob_name_must_match_content_and_pattern(tmp_path):
    with BundleWriter(tmp_path / "b.assay") as w:
        with pytest.raises(ValueError):
            w.add_blob("../x", [b"a"])
        with pytest.raises(ValueError):
            w.add_blob("0" * 64, [b"a"])  # content hash differs


def test_verify_parts_detects_tamper(tmp_path):
    src = tmp_path / "a.assay"
    with BundleWriter(src) as w:
        with w.part("tables/x.jsonl") as f:
            f.write(b'{"a": 1}\n')
        with w.part("tables/y.jsonl") as f:
            f.write(b'{"a": 2}\n')
        w.finish(_manifest())
    dst = tmp_path / "b.assay"
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w") as zo:
        for info in zi.infolist():
            data = zi.read(info.filename)
            if info.filename == "tables/x.jsonl":
                data = b'{"a": 9}\n'
            zo.writestr(info.filename, data)
    assert BundleReader(dst).verify_parts() == ["tables/x.jsonl"]


def test_writer_bounded_memory(tmp_path):
    one_mib = b"\x00" * MiB
    tracemalloc.start()
    try:
        with BundleWriter(tmp_path / "b.assay") as w:
            for i in range(3):
                tail = bytes([i + 1]) * 1024  # distinct content per blob
                h = hashlib.sha256()
                for _ in range(4):
                    h.update(one_mib)
                h.update(tail)
                w.add_blob(h.hexdigest(), iter([one_mib] * 4 + [tail]))
            w.finish(_manifest())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 10 * MiB


@pytest.mark.parametrize("name", [
    "../evil", "/abs", "tables/../x.jsonl", "tables/X.jsonl", "tables/a/b.jsonl",
    "blobs/xyz", "other.txt", "manifest.json", "tables/1a.jsonl",
])
def test_writer_rejects_bad_part_names(tmp_path, name):
    with BundleWriter(tmp_path / "b.assay") as w:
        with pytest.raises(ValueError):
            w.part(name)


def test_reader_rejects_untrusted_members(tmp_path):
    for bad in ["../evil", "/abs", "tables/../x.jsonl", "blobs/short", "readme.txt"]:
        p = tmp_path / "bad.assay"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("manifest.json", json.dumps(_manifest(parts={})))
            z.writestr(bad, b"x")
        with pytest.raises(ValueError):
            BundleReader(p)


def test_reader_rejects_bad_manifest_and_version(tmp_path):
    p = tmp_path / "nomf.assay"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("tables/x.jsonl", b"")
    with pytest.raises(ValueError):
        BundleReader(p)
    p2 = tmp_path / "ver.assay"
    with zipfile.ZipFile(p2, "w") as z:
        z.writestr("manifest.json", json.dumps(_manifest(format_version=99, parts={})))
    with pytest.raises(ValueError):
        BundleReader(p2)


def test_reader_rejects_bad_table_and_blob_args(tmp_path):
    p = tmp_path / "b.assay"
    with BundleWriter(p) as w:
        w.finish(_manifest())
    r = BundleReader(p)
    with pytest.raises(ValueError):
        list(r.rows("../x"))
    with pytest.raises(ValueError):
        r.blob("../x")
    assert list(r.rows("missing")) == []


def test_verify_reports_missing_part(tmp_path):
    src = tmp_path / "a.assay"
    with BundleWriter(src) as w:
        with w.part("tables/x.jsonl") as f:
            f.write(b"{}\n")
        w.finish(_manifest())
    dst = tmp_path / "b.assay"
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w") as zo:
        for info in zi.infolist():
            if info.filename != "tables/x.jsonl":
                zo.writestr(info.filename, zi.read(info.filename))
    assert BundleReader(dst).verify_parts() == ["tables/x.jsonl"]


def test_part_rows_counted(tmp_path):
    p = tmp_path / "b.assay"
    with BundleWriter(p) as w:
        with w.part("tables/x.jsonl") as f:
            f.write(encode_row({"a": 1}))
            f.write(encode_row({"a": 2}))
        w.finish(_manifest())
    assert BundleReader(p).manifest["parts"]["tables/x.jsonl"]["rows"] == 2
