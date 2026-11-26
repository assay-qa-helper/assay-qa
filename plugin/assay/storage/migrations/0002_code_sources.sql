-- Code analyses (tech analyst) are sources too, so knowledge can cite what the code says.
ALTER TABLE sources DROP CONSTRAINT sources_kind_check;
ALTER TABLE sources ADD CONSTRAINT sources_kind_check
  CHECK (kind IN ('document','issue_snapshot','observation','interview_answer','code'));
