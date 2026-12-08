"""Secret-leak scan: find a value in every text column of the database and in stored files."""
from __future__ import annotations

from pathlib import Path

TEXT_TYPES = ("text", "character varying", "jsonb", "json")


def find_in_db(conn, needle: str) -> list[tuple[str, str]]:
    """(table, column) pairs of every text, varchar, json and jsonb column in schema public whose ::text holds needle."""
    cols = conn.execute(
        "select table_name, column_name from information_schema.columns c "
        "where table_schema = 'public' and data_type = any(%s) "
        "and exists (select 1 from information_schema.tables t where t.table_schema = 'public' "
        "and t.table_name = c.table_name and t.table_type = 'BASE TABLE') "
        "order by table_name, ordinal_position", (list(TEXT_TYPES),)).fetchall()
    hits = []
    for row in cols:
        table, column = row["table_name"], row["column_name"]
        found = conn.execute(
            f'select 1 from "{table}" where strpos("{column}"::text, %s) > 0 limit 1', (needle,)).fetchone()
        if found:
            hits.append((table, column))
    return hits


def find_in_files(root: Path, needle: str) -> list[Path]:
    """Every file under root whose bytes contain needle."""
    raw = needle.encode()
    return [p for p in sorted(Path(root).rglob("*")) if p.is_file() and raw in p.read_bytes()]
