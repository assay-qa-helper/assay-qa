-- Self-exploration: feature areas, explorations, the exploration frontier, trial runs, app-map knowledge.

CREATE TABLE areas (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, seq)
);

CREATE TABLE area_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  area_id uuid NOT NULL REFERENCES areas(id),
  version integer NOT NULL,
  name text NOT NULL,
  description text NOT NULL DEFAULT '',
  parent_area_id uuid REFERENCES areas(id),
  status text NOT NULL CHECK (status IN ('proposed','confirmed','retired')),
  action_policy text NOT NULL DEFAULT 'look' CHECK (action_policy IN ('look','submit_safe','all')),
  exclusions jsonb NOT NULL DEFAULT '[]'::jsonb,
  author_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (area_id, version)
);

CREATE TABLE explorations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  environment text NOT NULL,
  roles jsonb NOT NULL,
  area_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  budget_minutes integer NOT NULL,
  budget_entries integer NOT NULL,
  status text NOT NULL DEFAULT 'awaiting_approval' CHECK (status IN ('awaiting_approval','active','finished')),
  safety jsonb NOT NULL,
  counts jsonb NOT NULL DEFAULT '{}'::jsonb,
  started_by uuid NOT NULL REFERENCES users(id),
  approved_by uuid REFERENCES users(id),
  approved_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);

CREATE TABLE frontier_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  area_id uuid REFERENCES areas(id),
  environment text NOT NULL,
  role text NOT NULL,
  locator text NOT NULL,
  title text NOT NULL DEFAULT '',
  status text NOT NULL DEFAULT 'found' CHECK (status IN ('found','explored','stale','off_limits')),
  reason text,
  exploration_id uuid REFERENCES explorations(id),
  claimed_by uuid REFERENCES explorations(id),
  claimed_at timestamptz,
  explored_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, environment, role, locator)
);

CREATE TABLE frontier_sources (
  entry_id uuid NOT NULL REFERENCES frontier_entries(id),
  source_id uuid NOT NULL REFERENCES sources(id),
  PRIMARY KEY (entry_id, source_id)
);

ALTER TABLE knowledge_items DROP CONSTRAINT knowledge_items_type_check;
ALTER TABLE knowledge_items ADD CONSTRAINT knowledge_items_type_check CHECK (type IN
  ('heuristic','flow','locator','check','test_data','environment','help_doc','domain_rule','page','role','entity'));
ALTER TABLE knowledge_items ADD COLUMN area_id uuid REFERENCES areas(id);
ALTER TABLE knowledge_revisions ADD COLUMN structured jsonb NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE test_versions ADD COLUMN area_ref text;

ALTER TABLE runs ADD COLUMN kind text NOT NULL DEFAULT 'official' CHECK (kind IN ('official','trial'));
ALTER TABLE runs DROP CONSTRAINT runs_verdict_check;
ALTER TABLE runs ADD CONSTRAINT runs_verdict_check CHECK (
  verdict IS NULL
  OR (kind = 'official' AND verdict IN ('pass','fail','blocked'))
  OR (kind = 'trial' AND verdict IN ('runnable','mismatch','not_runnable')));

ALTER TABLE gate_approvals ALTER COLUMN session_id DROP NOT NULL;
ALTER TABLE gate_approvals ADD COLUMN exploration_id uuid REFERENCES explorations(id);
ALTER TABLE gate_approvals ADD CONSTRAINT gate_approvals_target_check
  CHECK (session_id IS NOT NULL OR exploration_id IS NOT NULL);
