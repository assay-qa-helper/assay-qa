"""The .assay bundle: a zip with one JSON Lines part per table, blobs under blobs/, manifest last."""

from __future__ import annotations

import datetime as dt
import decimal
import hashlib
import json
import re
import uuid
import zipfile
from typing import IO, Iterable, Iterator

from assay.errors import Invalid

FORMAT_VERSION = 1
CHUNK = 1024 * 1024
MAX_LINE = 64 * 1024 * 1024  # one row; like the manifest cap, so a single giant line cannot exhaust memory

_TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_PART_RE = re.compile(r"^(?:tables/([a-z_][a-z0-9_]*)\.jsonl|blobs/([0-9a-f]{64}))$")
MANIFEST = "manifest.json"


def _check_part_name(name: str) -> None:
    if not isinstance(name, str) or not _PART_RE.fullmatch(name):
        raise ValueError(f"invalid bundle member name: {name!r}")


def _check_member_name(name: str) -> None:
    if name != MANIFEST:
        _check_part_name(name)


# ---- row encoding ---------------------------------------------------------------------------


def _default(v):
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        raise TypeError("bytea values never go into JSONL; blobs live under blobs/")
    raise TypeError(f"cannot encode {type(v).__name__}")


def encode_row(row: dict) -> bytes:
    return json.dumps(row, default=_default, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _decode_value(value, data_type: str):
    if value is None:
        return None
    if data_type == "uuid":
        return uuid.UUID(value)
    if data_type.startswith("timestamp"):
        return dt.datetime.fromisoformat(value)
    if data_type == "date":
        return dt.date.fromisoformat(value)
    if data_type.startswith("time"):
        return dt.time.fromisoformat(value)
    if data_type == "numeric":
        return decimal.Decimal(value)
    return value


def decode_row(table: str, row: dict, types: dict) -> dict:
    """Turn JSON values back into Python types; `types` is {column: information_schema data_type}."""
    if not _TABLE_RE.fullmatch(table):
        raise ValueError(f"invalid table name: {table!r}")
    return {k: _decode_value(v, types.get(k, "")) for k, v in row.items()}


# ---- writer ---------------------------------------------------------------------------------


class _HashingPart:
    """A writable zip member that hashes and counts as it writes."""

    def __init__(self, writer: "BundleWriter", name: str, count_rows: bool):
        self._writer = writer
        self._name = name
        self._f = writer._zip.open(name, "w", force_zip64=True)
        self._h = hashlib.sha256()
        self._bytes = 0
        self._rows = 0 if count_rows else None
        self._closed = False

    def write(self, data) -> int:
        data = bytes(data)
        self._h.update(data)
        self._bytes += len(data)
        if self._rows is not None:
            self._rows += data.count(b"\n")
        return self._f.write(data)

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._f.close()
        self._writer._open_part = None
        entry = {"sha256": self._h.hexdigest(), "bytes": self._bytes}
        if self._rows is not None:
            entry["rows"] = self._rows
        self._writer._parts[self._name] = entry

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class BundleWriter:
    def __init__(self, path):
        self._path = path
        self._zip = zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True)
        self._parts: dict[str, dict] = {}
        self._open_part = None
        self._finished = False

    def part(self, name: str) -> IO[bytes]:
        _check_part_name(name)
        if name in self._parts or self._open_part is not None:
            raise ValueError(f"part {name!r} is a duplicate or another part is still open")
        p = _HashingPart(self, name, count_rows=name.startswith("tables/"))
        self._open_part = p
        return p  # type: ignore[return-value]

    def add_blob(self, sha256: str, chunks: Iterable[bytes]) -> None:
        if not isinstance(sha256, str) or not _SHA_RE.fullmatch(sha256):
            raise ValueError(f"invalid blob name: {sha256!r}")
        part = self.part(f"blobs/{sha256}")
        try:
            for c in chunks:
                part.write(c)
        finally:
            part.close()
        if self._parts[f"blobs/{sha256}"]["sha256"] != sha256:
            raise ValueError(f"blob content does not hash to {sha256}")

    def finish(self, manifest: dict) -> None:
        if self._open_part is not None:
            raise ValueError("a part is still open")
        doc = dict(manifest)
        doc["parts"] = dict(self._parts)
        with self._zip.open(MANIFEST, "w", force_zip64=True) as f:
            f.write(json.dumps(doc, indent=2, sort_keys=True).encode("utf-8"))
        self._finished = True
        self._zip.close()

    def close(self) -> None:
        if self._open_part is not None:
            self._open_part.close()
        self._zip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# ---- reader ---------------------------------------------------------------------------------


class BundleReader:
    def __init__(self, path):
        self._zip = zipfile.ZipFile(path, "r")
        names = [i.filename for i in self._zip.infolist()]
        if len(set(names)) != len(names):
            self._zip.close()
            raise ValueError("bundle has duplicate members")
        try:
            for n in names:
                _check_member_name(n)
            if MANIFEST not in names:
                raise ValueError("bundle has no manifest.json")
            with self._zip.open(MANIFEST) as f:
                manifest = json.loads(f.read(64 * 1024 * 1024).decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("format_version") != FORMAT_VERSION:
                raise ValueError("unsupported bundle format_version")
            parts = manifest.get("parts")
            if not isinstance(parts, dict):
                raise ValueError("manifest has no parts")
            for n in parts:
                _check_part_name(n)
        except Exception:
            self._zip.close()
            raise
        self.manifest: dict = manifest
        self._names = set(names)

    def rows(self, table: str) -> Iterator[dict]:
        if not _TABLE_RE.fullmatch(table):
            raise ValueError(f"invalid table name: {table!r}")
        name = f"tables/{table}.jsonl"
        if name not in self._names:
            return
        with self._zip.open(name) as f:
            while line := f.readline(MAX_LINE + 1):
                if len(line) > MAX_LINE:
                    raise Invalid(f"bundle member {name} has a line longer than {MAX_LINE} bytes")
                if line.strip():
                    yield json.loads(line)

    def blob(self, sha256: str) -> IO[bytes]:
        if not isinstance(sha256, str) or not _SHA_RE.fullmatch(sha256):
            raise ValueError(f"invalid blob name: {sha256!r}")
        name = f"blobs/{sha256}"
        if name not in self._names:
            raise KeyError(name)
        return self._zip.open(name)

    def verify_parts(self) -> list[str]:
        bad = []
        for name, meta in self.manifest["parts"].items():
            if name not in self._names:
                bad.append(name)
                continue
            h = hashlib.sha256()
            n = 0
            with self._zip.open(name) as f:
                while chunk := f.read(CHUNK):
                    h.update(chunk)
                    n += len(chunk)
            if h.hexdigest() != meta.get("sha256") or n != meta.get("bytes"):
                bad.append(name)
        # members present but not listed in the manifest are also a mismatch
        for name in sorted(self._names - {MANIFEST} - set(self.manifest["parts"])):
            bad.append(name)
        return bad

    def close(self) -> None:
        self._zip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
