"""Transforms that upgrade an older bundle's rows, one schema version at a time.

`TRANSFORMS[n]` upgrades a row from schema version n to n+1: it receives `(table, row)` and returns the upgraded row
for n+1 (a transform never drops a row: the manifest's row counts are checked). A version with no entry changes
nothing, and a migration above MIN_BUNDLE_SCHEMA either has an entry or is listed, with a reason, in
NO_TRANSFORM_NEEDED. TRANSFORMS ships empty: no released schema needs one yet. `assay.bundle.restore` is the only caller (through `upgrade`).
"""
from __future__ import annotations

from typing import Callable, Iterator

from assay.errors import Invalid

# Bundles exist only from Assay 0.5.1, which is schema 30.
MIN_BUNDLE_SCHEMA = 30

TRANSFORMS: dict[int, Callable[[str, dict], dict]] = {}

# Migration numbers above MIN_BUNDLE_SCHEMA whose rows need no upgrade, each with a one-line reason.
NO_TRANSFORM_NEEDED: dict[int, str] = {
    31: "constraint and new empty table only; uid backfilled by default",
    32: "new nullable archive and retire columns (absent means not archived / not retired); triggers and a view",
    33: "new empty table (pair_marks) and the archive guard's lookup; no existing row changes",
    34: "one check constraint on pair_marks (a contradiction needs a reason); no existing row changes",
    35: "new empty table (imports), foreign keys on the import_id columns (null in older bundles) and wider kind "
        "checks; no existing row changes",
    36: "new empty tables (tm_links, tm_link_versions) and the archive guard's lookup; no existing row changes",
    37: "wider credentials type check (adds login_totp); no existing row changes",
    38: "a column comment only (steps may carry app); older steps are read unchanged",
    39: "new nullable columns runs.apps and run_steps.app (absent: the run used the default app)",
    40: "new empty table (test_reviews) and the archive guard's lookup; no existing row changes",
    42: "wider origin and source-kind checks and new nullable tm_links columns (origin defaults to published); "
        "no existing row changes",
    41: "new empty tables (anomalies, anomaly_evidence), a wider key_aliases kind check and the archive guard's "
        "lookup; no existing row changes",
}


def renamed_tables(from_version: int, to_version: int) -> dict[str, str]:
    """{old table name: new table name} for tables renamed between two schema versions; empty today.

    Restore maps the manifest's table names with this before comparing them with this Assay's tables.
    """
    return {}


def check_supported(from_version: int) -> None:
    if from_version < MIN_BUNDLE_SCHEMA:
        raise Invalid(f"this bundle's schema ({from_version}) predates bundles; back it up again with this Assay")


def upgrade(rows: Iterator[dict], table: str, from_version: int, to_version: int) -> Iterator[dict]:
    """Apply every transform from `from_version` up to `to_version`, in order, to each row."""
    check_supported(from_version)
    steps = [TRANSFORMS[v] for v in range(from_version, to_version) if v in TRANSFORMS]
    for row in rows:
        for step in steps:
            row = step(table, row)
        yield row
