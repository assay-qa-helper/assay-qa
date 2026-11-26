-- Assay core schema, version 1. Records are append-only except where noted.

CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  email text,
  is_local boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX users_local_name ON users (name) WHERE is_local;

CREATE TABLE projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key text NOT NULL UNIQUE,
  name text NOT NULL,
  settings jsonb NOT NULL DEFAULT '{}'::jsonb,
  settings_version integer NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sources (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  kind text NOT NULL CHECK (kind IN ('document','issue_snapshot','observation','interview_answer')),
  title text NOT NULL,
  content text NOT NULL,
  origin text NOT NULL,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  author_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', title || ' ' || content)) STORED
);
CREATE INDEX sources_tsv ON sources USING gin (tsv);
CREATE INDEX sources_project ON sources (project_id);

CREATE TABLE knowledge_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  type text NOT NULL CHECK (type IN ('heuristic','flow','locator','check','test_data','environment','help_doc','domain_rule')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE knowledge_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  item_id uuid NOT NULL REFERENCES knowledge_items(id),
  version integer NOT NULL,
  title text NOT NULL,
  body text NOT NULL,
  status text NOT NULL CHECK (status IN ('proposed','confirmed','disputed')),
  author_id uuid NOT NULL REFERENCES users(id),
  supersedes uuid REFERENCES knowledge_revisions(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', title || ' ' || body)) STORED,
  UNIQUE (item_id, version)
);
CREATE INDEX knowledge_revisions_tsv ON knowledge_revisions USING gin (tsv);

CREATE TABLE citations (
  revision_id uuid NOT NULL REFERENCES knowledge_revisions(id),
  source_id uuid NOT NULL REFERENCES sources(id),
  quote text NOT NULL
);

CREATE TABLE questions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  text text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved')),
  resolution text,
  resolved_by uuid REFERENCES users(id),
  resolved_revision_id uuid REFERENCES knowledge_revisions(id),
  resolved_at timestamptz,
  author_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE question_links (
  question_id uuid NOT NULL REFERENCES questions(id),
  source_id uuid REFERENCES sources(id),
  knowledge_item_id uuid REFERENCES knowledge_items(id),
  CHECK ((source_id IS NULL) <> (knowledge_item_id IS NULL))
);

CREATE TABLE tests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, seq)
);

CREATE TABLE test_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  test_id uuid NOT NULL REFERENCES tests(id),
  version integer NOT NULL,
  title text NOT NULL,
  preconditions text NOT NULL DEFAULT '',
  steps jsonb NOT NULL,
  story_ref text,
  status text NOT NULL CHECK (status IN ('draft','approved','retired')),
  author_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (test_id, version)
);

CREATE TABLE test_version_knowledge (
  test_version_id uuid NOT NULL REFERENCES test_versions(id),
  knowledge_revision_id uuid NOT NULL REFERENCES knowledge_revisions(id),
  PRIMARY KEY (test_version_id, knowledge_revision_id)
);

CREATE TABLE approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  subject_kind text NOT NULL,
  subject_id uuid NOT NULL,
  approver_id uuid NOT NULL REFERENCES users(id),
  note text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX approvals_subject ON approvals (subject_kind, subject_id);

CREATE TABLE runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  test_version_id uuid NOT NULL REFERENCES test_versions(id),
  environment text NOT NULL,
  method text NOT NULL CHECK (method IN ('agent_browser','manual')),
  driver text,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','finished')),
  actual text,
  verdict text CHECK (verdict IN ('pass','fail','blocked')),
  observations jsonb NOT NULL DEFAULT '[]'::jsonb,
  external jsonb NOT NULL DEFAULT '{}'::jsonb,
  author_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);

CREATE TABLE evidence (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL REFERENCES runs(id),
  label text NOT NULL,
  sha256 text NOT NULL,
  path text NOT NULL,
  size_bytes bigint NOT NULL,
  media_type text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  story_key text NOT NULL UNIQUE,
  version integer NOT NULL DEFAULT 1,
  state jsonb NOT NULL,
  updated_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE gate_approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL REFERENCES sessions(id),
  gate text NOT NULL,
  approver_id uuid NOT NULL REFERENCES users(id),
  note text,
  created_at timestamptz NOT NULL DEFAULT now(),
  cleared_at timestamptz
);
