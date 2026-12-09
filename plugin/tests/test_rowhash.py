import datetime
import uuid

from assay.bundle.rowhash import row_hash


def test_row_hash_stable_and_ignores_bookkeeping():
    rid = uuid.uuid4()
    now = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
    a = {"id": rid, "title": "T", "data": {"b": 1, "a": [1, 2]}, "updated_at": now}
    b = {"updated_at": now + datetime.timedelta(days=1), "data": {"a": [1, 2], "b": 1}, "title": "T", "id": rid}
    cols = ["title", "data"]
    assert row_hash("sessions", a, cols) == row_hash("sessions", b, cols)  # key order, bookkeeping do not matter
    assert row_hash("sessions", a, cols) == row_hash("sessions", a, list(reversed(cols)))  # column order too
    assert len(row_hash("sessions", a, cols)) == 64
    assert row_hash("sessions", {**a, "title": "U"}, cols) != row_hash("sessions", a, cols)
    assert row_hash("tests", a, cols) != row_hash("sessions", a, cols)
    assert row_hash("sessions", {**a, "title": None}, cols) != row_hash("sessions", {**a, "title": "None"}, cols)


def test_lifecycle_only_change_leaves_content_hash_equal(db):
    from assay.storage import registry

    row = {"id": uuid.uuid4(), "item_id": uuid.uuid4(), "version": 1, "title": "T", "body": "B", "status": "draft",
           "author_id": uuid.uuid4(), "supersedes": None, "created_at": "2026-01-01", "structured": None, "note": None,
           "session_id": None, "agent_run_id": None, "basis": None, "pending": False, "decided_by": None,
           "decided_at": None, "decision_note": None, "planned_for": None, "planned_when": None,
           "planned_flag": None, "planned_removal": False}
    with db.connect() as conn:
        cols = registry.content_columns(conn, "knowledge_revisions")
    decided = {**row, "status": "confirmed", "decided_by": uuid.uuid4(), "decision_note": "ok"}
    assert row_hash("knowledge_revisions", row, cols) == row_hash("knowledge_revisions", decided, cols)
    assert row_hash("knowledge_revisions", row, cols) != row_hash("knowledge_revisions", {**row, "body": "X"}, cols)
