-- A story keeps one session for its whole life: explorations of a story move into the story's session, a
-- reopening is recorded as an event, and a pull-request session can say which story session it relates to.
-- Written to be re-runnable: every step only touches what is not done yet.

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS merged_into uuid REFERENCES sessions(id);

CREATE TABLE IF NOT EXISTS session_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL REFERENCES sessions(id),
  kind text NOT NULL,
  actor_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS session_events_session ON session_events (session_id);

ALTER TABLE refs DROP CONSTRAINT IF EXISTS refs_rel_check;
ALTER TABLE refs ADD CONSTRAINT refs_rel_check CHECK (rel IN ('about','evidence','contradicts','verifies','derived_from',
                                   'produced_by','duplicates','supersedes','relates_to'));

-- Which story session does each exploration session belong to? An exploration names a story when its goal, the
-- tests of its trial rounds or its agent runs point to exactly one story key that has a session.
DROP TABLE IF EXISTS _story_merge;
CREATE TEMP TABLE _story_merge AS
WITH cand AS (
  SELECT e.id AS exploration_id, e.project_id, e.session_id AS old_id, c.story_key
  FROM explorations e
  JOIN sessions os ON os.id = e.session_id AND os.subject_kind = 'exploration' AND os.merged_into IS NULL
  CROSS JOIN LATERAL (
    SELECT m[1] AS story_key FROM regexp_matches(coalesce(e.goal, ''), '([A-Z][A-Z0-9_]*-[0-9]+)', 'g') AS m
    UNION
    SELECT tv.story_ref FROM trial_rounds r
      JOIN trial_round_tests rt ON rt.round_id = r.id
      JOIN test_versions tv ON tv.test_id = rt.test_id
      WHERE r.exploration_id = e.id AND tv.story_ref IS NOT NULL
    UNION
    SELECT a.item FROM agent_runs a
      WHERE a.session_id = e.session_id AND a.item ~ '^[A-Z][A-Z0-9_]*-[0-9]+$'
  ) c
),
story AS (
  SELECT DISTINCT ON (c.exploration_id, c.story_key) c.exploration_id, c.project_id, c.old_id, c.story_key, s.id AS new_id
  FROM cand c
  JOIN LATERAL (SELECT s.id FROM sessions s
                WHERE s.project_id = c.project_id AND s.subject_kind = 'story' AND s.subject_ref = c.story_key
                  AND s.merged_into IS NULL
                ORDER BY s.created_at DESC, s.seq DESC LIMIT 1) s ON true
  ORDER BY c.exploration_id, c.story_key
)
SELECT exploration_id, old_id, min(new_id::text)::uuid AS new_id
FROM story GROUP BY exploration_id, old_id HAVING count(*) = 1;

UPDATE agent_runs x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE questions x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE knowledge_revisions x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE sources x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE runs x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE test_versions x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE artifacts x SET session_id = m.new_id FROM _story_merge m WHERE x.session_id = m.old_id;
UPDATE explorations e SET session_id = m.new_id FROM _story_merge m WHERE e.id = m.exploration_id;
UPDATE sessions s SET merged_into = m.new_id FROM _story_merge m WHERE s.id = m.old_id;

DROP TABLE _story_merge;
