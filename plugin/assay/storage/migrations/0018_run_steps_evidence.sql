-- Step results per run, and evidence tied to a step and a kind.

CREATE TABLE run_steps (
  run_id uuid NOT NULL REFERENCES runs(id),
  step integer NOT NULL CHECK (step >= 1),
  status text NOT NULL CHECK (status IN ('passed','assertion_failed','mismatch','error','blocked',
                                         'skipped','not_run','missing_prerequisite')),
  action text NOT NULL, expected text NOT NULL DEFAULT '', actual text NOT NULL DEFAULT '',
  reason text NOT NULL DEFAULT '',
  credential_alias text,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, step)
);

ALTER TABLE evidence
  ADD COLUMN step integer CHECK (step >= 1),
  ADD COLUMN kind text CHECK (kind IS NULL OR kind IN ('screenshot','page_html','a11y','network','video','console')),
  ADD COLUMN attached_after_run boolean NOT NULL DEFAULT false;

UPDATE evidence SET
  step = nullif((substring(label from '(?i)^step (\d{1,9})'))::int, 0),
  kind = CASE WHEN media_type LIKE 'image/%' THEN 'screenshot'
              WHEN media_type LIKE 'video/%' THEN 'video'
              WHEN label LIKE 'network:%' THEN 'network'
              ELSE NULL END;
