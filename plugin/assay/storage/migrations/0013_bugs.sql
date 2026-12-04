-- Bugs found while testing: a draft until the user approves filing it, then the tracker issue it became (or one filed
-- by hand and linked). Each bug names the runs and tests it came from, so a run, a test and a trial round show it.
CREATE TABLE bugs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE,
  seq integer NOT NULL,
  summary text NOT NULL,
  description text NOT NULL DEFAULT '',
  fields jsonb NOT NULL DEFAULT '{}'::jsonb,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','filed','dismissed')),
  tracker_key text,
  tracker_url text,
  note text,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_by uuid REFERENCES users(id),
  decided_at timestamptz,
  UNIQUE (project_id, seq),
  CHECK ((status = 'filed') = (tracker_key IS NOT NULL))
);

CREATE TABLE bug_runs (
  bug_id uuid NOT NULL REFERENCES bugs(id),
  run_id uuid NOT NULL REFERENCES runs(id),
  PRIMARY KEY (bug_id, run_id)
);
CREATE INDEX bug_runs_run ON bug_runs (run_id);

CREATE TABLE bug_tests (
  bug_id uuid NOT NULL REFERENCES bugs(id),
  test_id uuid NOT NULL REFERENCES tests(id),
  PRIMARY KEY (bug_id, test_id)
);
CREATE INDEX bug_tests_test ON bug_tests (test_id);
