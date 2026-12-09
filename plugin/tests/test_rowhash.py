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
