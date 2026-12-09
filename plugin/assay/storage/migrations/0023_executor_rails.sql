-- Executor rails: data_issue step status and verdict, substituted-data notes, voided runs, video state.
ALTER TABLE run_steps DROP CONSTRAINT run_steps_status_check;
ALTER TABLE run_steps ADD CONSTRAINT run_steps_status_check CHECK (status IN
  ('passed','assertion_failed','mismatch','error','blocked','skipped','not_run','missing_prerequisite','data_issue'));
ALTER TABLE run_steps ADD COLUMN data_note text;

ALTER TABLE runs DROP CONSTRAINT runs_verdict_check;
ALTER TABLE runs ADD CONSTRAINT runs_verdict_check CHECK (
  verdict IS NULL
  OR (kind = 'official' AND verdict IN ('pass','fail','blocked','data_issue'))
  OR (kind = 'trial' AND verdict IN ('runnable','mismatch','not_runnable','data_issue')));

ALTER TABLE runs ADD COLUMN voided_at timestamptz;
ALTER TABLE runs ADD COLUMN void_reason text;
ALTER TABLE runs ADD COLUMN replaced_by uuid REFERENCES runs(id);
ALTER TABLE runs ADD COLUMN video text CHECK (video IN ('started','unavailable'));
ALTER TABLE runs ADD COLUMN video_reason text;
