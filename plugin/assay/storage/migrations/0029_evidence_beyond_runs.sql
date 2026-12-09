-- Phase 5: evidence is independent of runs (optional run, its own project, the agent run that added it) and its
-- bytes can live in the database as chunked blobs.
ALTER TABLE evidence ALTER COLUMN run_id DROP NOT NULL;

ALTER TABLE evidence
  ADD COLUMN IF NOT EXISTS project_id uuid REFERENCES projects(id),
  ADD COLUMN IF NOT EXISTS agent_run_id uuid REFERENCES agent_runs(id);

-- Set-based backfill from the run's test; no file is opened.
UPDATE evidence e SET project_id = t.project_id
FROM runs r
JOIN test_versions v ON v.id = r.test_version_id
JOIN tests t ON t.id = v.test_id
WHERE e.run_id = r.id AND e.project_id IS NULL;

ALTER TABLE evidence ALTER COLUMN project_id SET NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'evidence_run_or_plain_check') THEN
    ALTER TABLE evidence ADD CONSTRAINT evidence_run_or_plain_check
      CHECK (run_id IS NOT NULL OR (step IS NULL AND NOT attached_after_run));
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS evidence_project ON evidence (project_id);

CREATE TABLE IF NOT EXISTS evidence_blobs (
  sha256 text PRIMARY KEY,
  size_bytes bigint NOT NULL,
  chunk_count integer NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- The FK is deferred: chunks are written before the blob row, in one transaction.
CREATE TABLE IF NOT EXISTS evidence_blob_chunks (
  sha256 text NOT NULL REFERENCES evidence_blobs(sha256) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  seq integer NOT NULL,
  data bytea NOT NULL,
  PRIMARY KEY (sha256, seq)
);

-- A hash is only ever 64 lowercase hex digits (it becomes a cache file name). NOT VALID: rows from before this are
-- not scanned; every new or changed row is checked.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'evidence_sha256_check') THEN
    ALTER TABLE evidence ADD CONSTRAINT evidence_sha256_check CHECK (sha256 ~ '^[0-9a-f]{64}$') NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'evidence_blobs_sha256_check') THEN
    ALTER TABLE evidence_blobs ADD CONSTRAINT evidence_blobs_sha256_check CHECK (sha256 ~ '^[0-9a-f]{64}$') NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'evidence_blob_chunks_sha256_check') THEN
    ALTER TABLE evidence_blob_chunks ADD CONSTRAINT evidence_blob_chunks_sha256_check
      CHECK (sha256 ~ '^[0-9a-f]{64}$') NOT VALID;
  END IF;
END $$;
