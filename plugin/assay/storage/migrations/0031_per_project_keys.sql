-- Keys become unique per project, not globally: a project's tests, areas, ... may share a key with another project's,
-- which is what lets one project be merged into another. Project keys themselves stay globally unique, and sessions
-- already moved to (project_id, key) in 0015.
ALTER TABLE tests DROP CONSTRAINT tests_key_key;
ALTER TABLE tests ADD CONSTRAINT tests_project_key UNIQUE (project_id, key);
ALTER TABLE areas DROP CONSTRAINT areas_key_key;
ALTER TABLE areas ADD CONSTRAINT areas_project_key UNIQUE (project_id, key);
ALTER TABLE executions DROP CONSTRAINT executions_key_key;
ALTER TABLE executions ADD CONSTRAINT executions_project_key UNIQUE (project_id, key);
ALTER TABLE test_sets DROP CONSTRAINT test_sets_key_key;
ALTER TABLE test_sets ADD CONSTRAINT test_sets_project_key UNIQUE (project_id, key);
ALTER TABLE test_plans DROP CONSTRAINT test_plans_key_key;
ALTER TABLE test_plans ADD CONSTRAINT test_plans_project_key UNIQUE (project_id, key);
ALTER TABLE bugs DROP CONSTRAINT bugs_key_key;
ALTER TABLE bugs ADD CONSTRAINT bugs_project_key UNIQUE (project_id, key);
ALTER TABLE trial_rounds DROP CONSTRAINT trial_rounds_key_key;
ALTER TABLE trial_rounds ADD CONSTRAINT trial_rounds_project_key UNIQUE (project_id, key);

-- Where a merged-in key used to point: an old key keeps resolving to its new one.
CREATE TABLE key_aliases (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  kind text NOT NULL CHECK (kind IN ('test','area','execution','test_set','test_plan','bug','trial_round','session')),
  old_key text NOT NULL,
  new_key text NOT NULL,
  import_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, kind, old_key)
);

-- A stable identity for an event row, so a merge can tell one it already carried over from a new one.
ALTER TABLE test_area_events ADD COLUMN uid uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE test_area_events ADD CONSTRAINT test_area_events_uid_key UNIQUE (uid);
