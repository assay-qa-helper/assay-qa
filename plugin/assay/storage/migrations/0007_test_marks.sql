-- Two marks on a test: obsolete (never run) and needs change (runs with a warning; the agent drafts a revision).
ALTER TABLE tests
  ADD COLUMN obsolete_at timestamptz,
  ADD COLUMN obsolete_by uuid REFERENCES users(id),
  ADD COLUMN needs_change_note text,
  ADD COLUMN needs_change_at timestamptz,
  ADD COLUMN needs_change_by uuid REFERENCES users(id);

ALTER TABLE execution_items ADD COLUMN needs_change jsonb;
