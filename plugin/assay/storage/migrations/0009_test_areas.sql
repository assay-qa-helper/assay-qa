-- Areas as a map of the app: a test belongs to any number of areas through a membership beside the test (changing it
-- makes no new version), and the run rule reads the test's origin instead of its area. test_versions.area_ref stays
-- for old versions only; nothing writes it any more.
CREATE TABLE test_areas (
  test_id uuid NOT NULL REFERENCES tests(id),
  area_id uuid NOT NULL REFERENCES areas(id),
  added_by uuid NOT NULL REFERENCES users(id),
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (test_id, area_id)
);
CREATE INDEX test_areas_area ON test_areas (area_id);

CREATE TABLE test_area_events (
  id bigserial PRIMARY KEY,
  test_id uuid NOT NULL REFERENCES tests(id),
  area_id uuid NOT NULL REFERENCES areas(id),
  action text NOT NULL CHECK (action IN ('added','removed')),
  actor_id uuid NOT NULL REFERENCES users(id),
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX test_area_events_test ON test_area_events (test_id, at);

ALTER TABLE tests ADD COLUMN origin text NOT NULL DEFAULT 'story' CHECK (origin IN ('story','exploration'));

CREATE TABLE area_suggestions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  test_id uuid NOT NULL REFERENCES tests(id),
  area_id uuid REFERENCES areas(id),
  new_name text,
  reason text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','accepted','dismissed')),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_by uuid REFERENCES users(id),
  decided_at timestamptz,
  CHECK (area_id IS NOT NULL OR new_name IS NOT NULL)
);

-- Backfill: each test's latest version's area becomes its membership, added by that version's author.
WITH latest AS (
  SELECT DISTINCT ON (v.test_id) v.test_id, v.area_ref, v.author_id, v.created_at
  FROM test_versions v ORDER BY v.test_id, v.version DESC
), m AS (
  INSERT INTO test_areas (test_id, area_id, added_by, added_at)
  SELECT l.test_id, a.id, l.author_id, l.created_at
  FROM latest l JOIN tests t ON t.id = l.test_id JOIN areas a ON a.key = l.area_ref AND a.project_id = t.project_id
  RETURNING test_id, area_id, added_by, added_at
)
INSERT INTO test_area_events (test_id, area_id, action, actor_id, at)
SELECT test_id, area_id, 'added', added_by, added_at FROM m;

-- A test came from exploration when any of its versions had an area and no story: the old run rule gated such a
-- version, and no gate gets weaker.
UPDATE tests t SET origin = 'exploration'
WHERE EXISTS (SELECT 1 FROM test_versions v
              WHERE v.test_id = t.id AND v.area_ref IS NOT NULL AND v.story_ref IS NULL);
