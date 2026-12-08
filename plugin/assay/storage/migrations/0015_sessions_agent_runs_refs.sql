-- Sessions get keys, subjects and a lifecycle; agent runs, refs and session provenance are added.

ALTER TABLE projects ADD COLUMN uid uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE projects ADD CONSTRAINT projects_uid_key UNIQUE (uid);

ALTER TABLE sessions DROP CONSTRAINT sessions_story_key_key;
ALTER TABLE sessions
  ADD COLUMN key text,
  ADD COLUMN seq integer,
  ADD COLUMN subject_kind text NOT NULL DEFAULT 'story'
    CHECK (subject_kind IN ('story','pr','exploration','bug','execution','adhoc')),
  ADD COLUMN subject_ref text,
  ADD COLUMN title text,
  ADD COLUMN lifecycle text NOT NULL DEFAULT 'open' CHECK (lifecycle IN ('open','closed','cancelled')),
  ADD COLUMN closed_at timestamptz,
  ADD COLUMN created_by uuid REFERENCES users(id);

UPDATE sessions s SET
  subject_ref = s.story_key,
  subject_kind = CASE WHEN EXISTS (SELECT 1 FROM executions e WHERE e.key = s.story_key)
                      THEN 'execution' ELSE 'story' END,
  created_by = s.updated_by,
  lifecycle = CASE WHEN s.state->>'status' IN ('done','closed') THEN 'closed' ELSE 'open' END,
  closed_at = CASE WHEN s.state->>'status' IN ('done','closed') THEN s.updated_at END;

UPDATE sessions s SET seq = n.seq, key = p.key || '-W' || n.seq
FROM (SELECT id, row_number() OVER (PARTITION BY project_id ORDER BY created_at, id) AS seq FROM sessions) n,
     projects p
WHERE s.id = n.id AND p.id = s.project_id;

ALTER TABLE sessions
  ALTER COLUMN key SET NOT NULL,
  ALTER COLUMN seq SET NOT NULL,
  ALTER COLUMN created_by SET NOT NULL,
  ALTER COLUMN subject_ref SET NOT NULL,
  ALTER COLUMN subject_kind DROP DEFAULT;
ALTER TABLE sessions ADD CONSTRAINT sessions_project_key_key UNIQUE (project_id, key);
ALTER TABLE sessions ADD CONSTRAINT sessions_project_seq_key UNIQUE (project_id, seq);
CREATE INDEX sessions_subject ON sessions (project_id, subject_kind, subject_ref);

CREATE TABLE agent_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  session_id uuid REFERENCES sessions(id),
  agent text NOT NULL, mode text, item text NOT NULL,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','aborted','failed')),
  claude_agent_id text,
  host text NOT NULL,
  started_by uuid NOT NULL REFERENCES users(id),
  started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, note text,
  browser text,
  claude_session_id text,
  bound_at timestamptz
);
CREATE UNIQUE INDEX agent_runs_claude ON agent_runs (claude_agent_id) WHERE claude_agent_id IS NOT NULL;

CREATE TABLE refs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  from_kind text NOT NULL, from_id uuid NOT NULL, from_version integer,
  rel text NOT NULL CHECK (rel IN ('about','evidence','contradicts','verifies','derived_from',
                                   'produced_by','duplicates','supersedes')),
  to_kind text NOT NULL, to_id uuid NOT NULL, to_version integer,
  to_step integer,
  note text,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX refs_from ON refs (from_kind, from_id);
CREATE INDEX refs_to   ON refs (to_kind, to_id);

ALTER TABLE questions ADD COLUMN session_id uuid REFERENCES sessions(id),
                      ADD COLUMN agent_run_id uuid REFERENCES agent_runs(id);
ALTER TABLE knowledge_revisions ADD COLUMN session_id uuid REFERENCES sessions(id),
                                ADD COLUMN agent_run_id uuid REFERENCES agent_runs(id);
ALTER TABLE sources ADD COLUMN session_id uuid REFERENCES sessions(id),
                    ADD COLUMN agent_run_id uuid REFERENCES agent_runs(id);
ALTER TABLE runs ADD COLUMN session_id uuid REFERENCES sessions(id),
                 ADD COLUMN agent_run_id uuid REFERENCES agent_runs(id);
ALTER TABLE bugs ADD COLUMN session_id uuid REFERENCES sessions(id),
                 ADD COLUMN agent_run_id uuid REFERENCES agent_runs(id);
