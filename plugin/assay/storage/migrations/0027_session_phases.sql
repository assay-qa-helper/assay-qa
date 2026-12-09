-- Session phases: who is doing what, logged on entry as session_events of kind 'phase'.
ALTER TABLE session_events
  ADD COLUMN IF NOT EXISTS phase text,
  ADD COLUMN IF NOT EXISTS step text,
  ADD COLUMN IF NOT EXISTS agent_run_id uuid REFERENCES agent_runs(id),
  ADD COLUMN IF NOT EXISTS done boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS implicit boolean NOT NULL DEFAULT false;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'session_events_phase_check') THEN
    ALTER TABLE session_events ADD CONSTRAINT session_events_phase_check CHECK (kind <> 'phase' OR phase IS NOT NULL);
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS session_events_person ON session_events (session_id, actor_id, agent_run_id, created_at DESC);
