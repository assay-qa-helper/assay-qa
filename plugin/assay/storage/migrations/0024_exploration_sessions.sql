-- Explorations are sessions; test versions record the session and agent run that made them.
-- Written to be re-runnable: every step only touches what is not set yet.

ALTER TABLE explorations ADD COLUMN IF NOT EXISTS session_id uuid REFERENCES sessions(id);
ALTER TABLE test_versions
  ADD COLUMN IF NOT EXISTS session_id uuid REFERENCES sessions(id),
  ADD COLUMN IF NOT EXISTS agent_run_id uuid REFERENCES agent_runs(id),
  ADD COLUMN IF NOT EXISTS provenance text
    CHECK (provenance IN ('recorded','exact','story','inferred','unknown','set_by_user'));

-- 1. One session per exploration (an exploration that already has one keeps it).
WITH todo AS (
  SELECT e.id, e.project_id, e.goal, e.environment, e.started_by, e.created_at, e.finished_at,
         p.key AS pkey
  FROM explorations e JOIN projects p ON p.id = e.project_id
  WHERE e.session_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.project_id = e.project_id
                    AND s.subject_kind = 'exploration' AND s.subject_ref = e.id::text)
),
numbered AS (
  SELECT t.*,
         coalesce((SELECT max(seq) FROM sessions s WHERE s.project_id = t.project_id), 0)
           + row_number() OVER (PARTITION BY t.project_id ORDER BY t.created_at, t.id) AS seq
  FROM todo t
)
INSERT INTO sessions (project_id, story_key, subject_kind, subject_ref, title, lifecycle, closed_at, state,
                      seq, key, created_by, updated_by, created_at, updated_at)
SELECT project_id, id::text, 'exploration', id::text,
       coalesce(nullif(btrim(goal), ''), 'Exploration ' || environment || ' ' || to_char(created_at, 'YYYY-MM-DD')),
       CASE WHEN finished_at IS NOT NULL THEN 'closed' ELSE 'open' END, finished_at,
       jsonb_build_object('flow', 'exploration', 'mode', 'survey',
                          'status', CASE WHEN finished_at IS NOT NULL THEN 'done' ELSE 'active' END,
                          'agents', '{}'::jsonb, 'artifacts', '{}'::jsonb),
       seq, pkey || '-W' || seq, started_by, started_by, created_at, coalesce(finished_at, created_at)
FROM numbered;

UPDATE explorations e SET session_id = s.id
FROM (SELECT DISTINCT ON (project_id, subject_ref) id, project_id, subject_ref
      FROM sessions WHERE subject_kind = 'exploration'
      ORDER BY project_id, subject_ref, created_at DESC, seq DESC) s
WHERE e.session_id IS NULL AND s.project_id = e.project_id AND s.subject_ref = e.id::text;

UPDATE sessions s SET lifecycle = 'closed', closed_at = coalesce(e.finished_at, now())
FROM explorations e
WHERE e.session_id = s.id AND e.finished_at IS NOT NULL AND s.lifecycle = 'open';

-- 2. The exploration's agent runs (an explorer dispatched with the exploration id as its item) and everything
--    they or the exploration's trial rounds produced.
UPDATE agent_runs a SET session_id = e.session_id
FROM explorations e
WHERE a.session_id IS NULL AND a.project_id = e.project_id AND a.agent = 'explorer'
  AND a.item = e.id::text AND e.session_id IS NOT NULL;

UPDATE knowledge_revisions x SET session_id = a.session_id FROM agent_runs a
 WHERE x.session_id IS NULL AND x.agent_run_id = a.id AND a.session_id IS NOT NULL
   AND EXISTS (SELECT 1 FROM explorations e WHERE e.session_id = a.session_id);
UPDATE questions x SET session_id = a.session_id FROM agent_runs a
 WHERE x.session_id IS NULL AND x.agent_run_id = a.id AND a.session_id IS NOT NULL
   AND EXISTS (SELECT 1 FROM explorations e WHERE e.session_id = a.session_id);
UPDATE sources x SET session_id = a.session_id FROM agent_runs a
 WHERE x.session_id IS NULL AND x.agent_run_id = a.id AND a.session_id IS NOT NULL
   AND EXISTS (SELECT 1 FROM explorations e WHERE e.session_id = a.session_id);
UPDATE runs x SET session_id = a.session_id FROM agent_runs a
 WHERE x.session_id IS NULL AND x.agent_run_id = a.id AND a.session_id IS NOT NULL
   AND EXISTS (SELECT 1 FROM explorations e WHERE e.session_id = a.session_id);
UPDATE runs x SET session_id = e.session_id FROM trial_rounds r JOIN explorations e ON e.id = r.exploration_id
 WHERE x.session_id IS NULL AND x.trial_round_id = r.id AND e.session_id IS NOT NULL;

-- 3. Provenance of each test's version 1 (never overwrites one that is already set), first rule that applies.
-- exact: it ran in, or was named by, a trial round of an exploration.
UPDATE test_versions v SET session_id = x.session_id, provenance = 'exact'
FROM (SELECT DISTINCT ON (t.id) t.id AS test_id, e.session_id
      FROM tests t
      JOIN LATERAL (
        SELECT r.exploration_id, r.created_at FROM trial_rounds r
        WHERE r.exploration_id IS NOT NULL
          AND (EXISTS (SELECT 1 FROM trial_round_tests m WHERE m.round_id = r.id AND m.test_id = t.id)
               OR EXISTS (SELECT 1 FROM runs u JOIN test_versions tv ON tv.id = u.test_version_id
                          WHERE u.trial_round_id = r.id AND tv.test_id = t.id))
      ) rr ON true
      JOIN explorations e ON e.id = rr.exploration_id AND e.session_id IS NOT NULL
      ORDER BY t.id, rr.created_at DESC) x
WHERE v.test_id = x.test_id AND v.version = 1 AND v.provenance IS NULL;

-- story: its story_ref names a story session of the project.
UPDATE test_versions v SET session_id = x.session_id, provenance = 'story'
FROM (SELECT t.id AS test_id, s.id AS session_id
      FROM tests t JOIN test_versions v1 ON v1.test_id = t.id AND v1.version = 1
      JOIN LATERAL (
        SELECT s.id FROM sessions s
        WHERE s.project_id = t.project_id AND s.subject_kind = 'story' AND s.subject_ref = v1.story_ref
        ORDER BY (s.created_at <= v1.created_at) DESC,
                 CASE WHEN s.created_at <= v1.created_at THEN s.created_at END DESC,
                 s.created_at ASC
        LIMIT 1) s ON true
      WHERE v1.story_ref IS NOT NULL AND v1.provenance IS NULL) x
WHERE v.test_id = x.test_id AND v.version = 1 AND v.provenance IS NULL;

-- inferred: created after an exploration started and before it finished + 2 hours (no finish: the same day);
-- several match: the latest one that started before it.
UPDATE test_versions v SET session_id = x.session_id, provenance = 'inferred'
FROM (SELECT t.id AS test_id, e.session_id
      FROM tests t JOIN test_versions v1 ON v1.test_id = t.id AND v1.version = 1
      JOIN LATERAL (
        SELECT e.session_id FROM explorations e
        WHERE e.project_id = t.project_id AND e.session_id IS NOT NULL
          AND e.created_at < v1.created_at
          AND (CASE WHEN e.finished_at IS NOT NULL THEN v1.created_at <= e.finished_at + interval '2 hours'
                    ELSE (v1.created_at AT TIME ZONE 'UTC')::date = (e.created_at AT TIME ZONE 'UTC')::date END)
        ORDER BY e.created_at DESC, e.id LIMIT 1) e ON true
      WHERE v1.provenance IS NULL) x
WHERE v.test_id = x.test_id AND v.version = 1 AND v.provenance IS NULL;

UPDATE test_versions SET provenance = 'unknown' WHERE version = 1 AND provenance IS NULL;
