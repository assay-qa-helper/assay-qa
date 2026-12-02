-- Test sets, test plans and executions (rounds of runs), plus sub-executions (reruns).

CREATE TABLE test_sets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  name text NOT NULL,
  description text NOT NULL DEFAULT '',
  area_id uuid REFERENCES areas(id),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  archived_at timestamptz,
  UNIQUE (project_id, seq)
);

CREATE TABLE test_set_members (
  set_id uuid NOT NULL REFERENCES test_sets(id),
  test_id uuid NOT NULL REFERENCES tests(id),
  added_by uuid NOT NULL REFERENCES users(id),
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (set_id, test_id)
);

CREATE TABLE test_plans (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  name text NOT NULL,
  description text NOT NULL DEFAULT '',
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  archived_at timestamptz,
  UNIQUE (project_id, seq)
);

CREATE TABLE test_plan_entries (
  plan_id uuid NOT NULL REFERENCES test_plans(id),
  kind text NOT NULL CHECK (kind IN ('test','set')),
  ref_id uuid NOT NULL,
  position integer NOT NULL,
  added_by uuid NOT NULL REFERENCES users(id),
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (plan_id, kind, ref_id)
);

CREATE TABLE test_plan_links (
  plan_id uuid NOT NULL REFERENCES test_plans(id),
  tracker_key text NOT NULL,
  kind text NOT NULL DEFAULT 'other' CHECK (kind IN ('story','bug','other')),
  PRIMARY KEY (plan_id, tracker_key)
);

CREATE TABLE executions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  title text NOT NULL,
  environment text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','finished')),
  parent_execution_id uuid REFERENCES executions(id),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (project_id, seq),
  CHECK (parent_execution_id IS NULL OR parent_execution_id <> id)
);

CREATE TABLE execution_plans (
  execution_id uuid NOT NULL REFERENCES executions(id),
  plan_id uuid NOT NULL REFERENCES test_plans(id),
  PRIMARY KEY (execution_id, plan_id)
);

CREATE TABLE execution_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  execution_id uuid NOT NULL REFERENCES executions(id),
  test_id uuid NOT NULL REFERENCES tests(id),
  test_version_id uuid NOT NULL REFERENCES test_versions(id),
  position integer NOT NULL,
  from_plan_id uuid REFERENCES test_plans(id),
  UNIQUE (execution_id, test_id)
);

ALTER TABLE runs ADD COLUMN execution_item_id uuid REFERENCES execution_items(id);
CREATE INDEX runs_execution_item ON runs (execution_item_id);

-- Wrap every existing official run in a one-item execution, keyed in creation order per project.
CREATE TEMP TABLE run_wrap ON COMMIT DROP AS
SELECT r.id AS run_id, gen_random_uuid() AS execution_id, gen_random_uuid() AS item_id,
       t.project_id, t.id AS test_id, t.key AS test_key, r.test_version_id, r.environment, r.author_id,
       r.created_at, coalesce(r.finished_at, r.created_at) AS finished_at,
       row_number() OVER (PARTITION BY t.project_id ORDER BY r.created_at, r.id) AS n
FROM runs r JOIN test_versions tv ON tv.id = r.test_version_id JOIN tests t ON t.id = tv.test_id
WHERE r.kind = 'official';

INSERT INTO executions (id, project_id, key, seq, title, environment, status, created_by, created_at, finished_at)
SELECT w.execution_id, w.project_id, p.key || '-E' || w.n, w.n, 'Run of ' || w.test_key || ' (before executions)',
       w.environment, 'finished', w.author_id, w.created_at, w.finished_at
FROM run_wrap w JOIN projects p ON p.id = w.project_id;

INSERT INTO execution_items (id, execution_id, test_id, test_version_id, position)
SELECT item_id, execution_id, test_id, test_version_id, 1 FROM run_wrap;

UPDATE runs SET execution_item_id = w.item_id FROM run_wrap w WHERE runs.id = w.run_id;
