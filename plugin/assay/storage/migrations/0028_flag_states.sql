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

-- When the state held: the evidence run's time for an observed state, the recording time for a declared one.
ALTER TABLE flag_states ADD COLUMN IF NOT EXISTS effective_at timestamptz;
UPDATE flag_states f SET effective_at = coalesce((SELECT r.created_at FROM runs r WHERE r.id = f.evidence_run_id), f.created_at)
  WHERE f.effective_at IS NULL;
ALTER TABLE flag_states ALTER COLUMN effective_at SET DEFAULT now();
ALTER TABLE flag_states ALTER COLUMN effective_at SET NOT NULL;

DROP INDEX IF EXISTS flag_states_latest;
CREATE INDEX IF NOT EXISTS flag_states_latest_eff ON flag_states (project_id, flag, environment, effective_at DESC);
