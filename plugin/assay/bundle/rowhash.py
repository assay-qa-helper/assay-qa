"""Content hash of one row over its compared columns, for the importer's identical / conflict decision."""
from __future__ import annotations

import hashlib
import json


def row_hash(table: str, row: dict, columns: list[str]) -> str:
    """sha256 over the canonical JSON of `table` and the compared `columns` (sorted by name) of `row`.

    The caller passes the row after the user and foreign-key remap, and `columns` from
    `registry.compare_columns` (bookkeeping and the primary key left out). Values that JSON lacks (uuid, datetime,
    Decimal) are written as their string form; a missing column raises KeyError rather than hashing as null.
    """
    payload = {"table": table, "columns": {c: row[c] for c in sorted(columns)}}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
