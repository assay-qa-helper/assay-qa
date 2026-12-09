-- Feature flag state per environment, recorded as a fact (declared by a person, or observed in a run).
-- History is kept; the latest row per (project, flag, environment) is the state.
CREATE TABLE IF NOT EXISTS flag_states (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  flag text NOT NULL,
  environment text NOT NULL,
  state text NOT NULL CHECK (state IN ('on', 'off', 'partial')),
  note text,
  basis text NOT NULL CHECK (basis IN ('declared', 'observed')),
  evidence_run_id uuid REFERENCES runs(id),
  actor_id uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (basis <> 'observed' OR evidence_run_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS flag_states_latest ON flag_states (project_id, flag, environment, created_at DESC);
