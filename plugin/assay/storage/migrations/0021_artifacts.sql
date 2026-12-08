-- Artifacts: versioned documents a session produces; posts record what was sent to GitHub or the tracker.
CREATE TABLE artifacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  session_id uuid REFERENCES sessions(id),
  kind text NOT NULL CHECK (kind IN ('analysis','grooming','test_design','review','coverage',
                                     'pr_check','handoff_spec','execution_report','exploration_report','note')),
  key text NOT NULL, seq integer NOT NULL,           -- {PROJECT}-D{seq}, unique per project
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, seq)
);
CREATE INDEX artifacts_session ON artifacts (session_id);

CREATE TABLE artifact_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  artifact_id uuid NOT NULL REFERENCES artifacts(id),
  version integer NOT NULL,
  title text NOT NULL,
  body_md text NOT NULL,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  status text NOT NULL CHECK (status IN ('draft','approved','superseded')),
  author_id uuid NOT NULL REFERENCES users(id),
  agent_run_id uuid REFERENCES agent_runs(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (artifact_id, version)
);
CREATE INDEX artifact_versions_artifact ON artifact_versions (artifact_id);

CREATE TABLE artifact_posts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  artifact_version_id uuid NOT NULL REFERENCES artifact_versions(id),
  target text NOT NULL,          -- 'owner/name#n' or a tracker key
  url text, sha256 text NOT NULL,
  posted_by uuid NOT NULL REFERENCES users(id),
  posted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX artifact_posts_version ON artifact_posts (artifact_version_id);

-- Backfill: each session's analysis source becomes an analysis artifact (its sources stay).
CREATE TEMP TABLE analysis_backfill ON COMMIT DROP AS
SELECT gen_random_uuid() AS artifact_id, s.id AS session_id, src.id AS source_id, src.project_id,
       src.title, src.content, src.author_id, src.created_at,
       row_number() OVER (PARTITION BY src.project_id ORDER BY src.created_at, src.id) AS seq,
       EXISTS (SELECT 1 FROM gate_approvals g
               WHERE g.session_id = s.id AND g.gate = 'analysis' AND g.cleared_at IS NULL) AS approved
FROM (SELECT id, project_id,
             CASE WHEN state->'artifacts'->>'analysis' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                  THEN (state->'artifacts'->>'analysis')::uuid END AS source_id
      FROM sessions) s
JOIN sources src ON src.id = s.source_id AND src.project_id = s.project_id;

INSERT INTO artifacts (id, project_id, session_id, kind, key, seq, created_at)
SELECT b.artifact_id, b.project_id, b.session_id, 'analysis', p.key || '-D' || b.seq, b.seq, b.created_at
FROM analysis_backfill b JOIN projects p ON p.id = b.project_id;

INSERT INTO artifact_versions (artifact_id, version, title, body_md, status, author_id, created_at)
SELECT artifact_id, 1, title, content, CASE WHEN approved THEN 'approved' ELSE 'draft' END, author_id, created_at
FROM analysis_backfill;

INSERT INTO refs (project_id, from_kind, from_id, rel, to_kind, to_id, created_by)
SELECT project_id, 'artifact', artifact_id, 'derived_from', 'source', source_id, author_id
FROM analysis_backfill;
