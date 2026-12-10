-- A contradiction mark always says why: a relabel or a hand-made mark carries its reason, so the database refuses one
-- without (6.0 final review).
ALTER TABLE pair_marks ADD CONSTRAINT pair_marks_contradiction_reason
  CHECK (label <> 'possible_contradiction' OR (reason IS NOT NULL AND btrim(reason) <> ''));
