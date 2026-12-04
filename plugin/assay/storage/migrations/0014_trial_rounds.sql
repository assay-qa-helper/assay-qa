-- A trial round: one "explore and test" pass trying its drafts on one environment. It knows its drafts, who started
-- it and why (the exploration's goal, or one given), so rounds never depend on timing. Trial runs from before rounds
-- existed have none (the UI still groups those by time).
CREATE TABLE trial_rounds (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  environment text NOT NULL,
  goal text,
  exploration_id uuid REFERENCES explorations(id),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','finished')),
  started_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (project_id, seq)
);

CREATE TABLE trial_round_tests (
  round_id uuid NOT NULL REFERENCES trial_rounds(id),
  test_id uuid NOT NULL REFERENCES tests(id),
  position integer NOT NULL,
  PRIMARY KEY (round_id, test_id)
);

ALTER TABLE runs ADD COLUMN trial_round_id uuid REFERENCES trial_rounds(id);
CREATE INDEX runs_trial_round ON runs (trial_round_id);
