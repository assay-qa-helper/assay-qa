"""Chunked, content-addressed evidence bytes in the database. Callers pass their own connection, so a write joins
the caller's transaction; reads fetch one chunk per query so memory stays near one chunk."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import BinaryIO

from assay import paths
from assay.errors import Invalid, NotFound

CHUNK_BYTES = 4 * 1024 * 1024


_SHA_RE = re.compile(r"[0-9a-f]{64}")


def cache_path(sha256: str) -> Path:
    """The cache file of a blob. The only place a hash becomes a path, so a hash that is not 64 lowercase hex digits
    (a damaged or hostile row) can never point outside the evidence store."""
    if not isinstance(sha256, str) or not _SHA_RE.fullmatch(sha256):
        raise NotFound("evidence has an invalid sha256; its file cannot be located")
    return paths.evidence_dir() / sha256[:2] / sha256


def has(conn, sha256: str) -> bool:
    return conn.execute("select 1 from evidence_blobs where sha256 = %s", (sha256,)).fetchone() is not None


def _pieces(src: Path | bytes | BinaryIO):
    if isinstance(src, (bytes, bytearray, memoryview)):
        view = memoryview(src)
        for i in range(0, len(view), CHUNK_BYTES):
            yield view[i:i + CHUNK_BYTES]
        return
    if hasattr(src, "read"):  # a stream (a bundle member): read one chunk at a time, never the whole
        while chunk := _read_full(src):
            yield chunk
        return
    with Path(src).open("rb") as fh:
        while chunk := fh.read(CHUNK_BYTES):
            yield chunk


def _read_full(fh) -> bytes:
    """Up to CHUNK_BYTES from a stream, so chunks have the same boundaries whatever the stream's read sizes."""
    buf = bytearray()
    while len(buf) < CHUNK_BYTES:
        part = fh.read(CHUNK_BYTES - len(buf))
        if not part:
            break
        buf += part
    return bytes(buf)


def put(conn, sha256: str, src: Path | bytes | BinaryIO) -> bool:
    """Store the bytes under their sha256 (from a path, bytes or a readable stream). True when new bytes were stored,
    False when the blob already existed. Chunks go in before the blob row (the chunk FK is deferred to commit)."""
    if has(conn, sha256):
        return False
    seq = size = 0
    h = hashlib.sha256()
    for piece in _pieces(src):
        h.update(piece)
        conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values (%s, %s, %s) "
                     "on conflict do nothing", (sha256, seq, piece))
        seq += 1
        size += len(piece)
    if h.hexdigest() != sha256:
        raise Invalid(f"evidence bytes do not match sha256 {sha256}; not stored")
    cur = conn.execute("insert into evidence_blobs (sha256, size_bytes, chunk_count) values (%s, %s, %s) "
                       "on conflict do nothing", (sha256, size, seq))
    return cur.rowcount == 1


def stream_to(conn, sha256: str, dest: Path) -> None:
    """Write the blob to `dest`, chunk by chunk, verifying size and sha256 before the atomic move."""
    cache_path(sha256)  # refuses anything that is not a sha256, whatever `dest` is
    blob = conn.execute("select size_bytes, chunk_count from evidence_blobs where sha256 = %s", (sha256,)).fetchone()
    if not blob:
        raise NotFound(f"evidence blob {sha256} does not exist")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmpname = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
    tmp = Path(tmpname)
    h = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            for seq in range(blob["chunk_count"]):
                row = conn.execute("select data from evidence_blob_chunks where sha256 = %s and seq = %s",
                                   (sha256, seq)).fetchone()
                if row is None:
                    raise NotFound(f"evidence blob {sha256} is corrupt")
                data = row["data"]
                h.update(data)
                size += len(data)
                out.write(data)
                del data, row
        if size != blob["size_bytes"] or h.hexdigest() != sha256:
            raise NotFound(f"evidence blob {sha256} is corrupt")
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
