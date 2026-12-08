-- Past PR checks exist only as saved analyses (sources with origin 'pr-check:<owner/name>#<n>').
-- Give each one a closed pr session so it shows with its work; sources keep their content and id.
WITH checks AS (
  SELECT project_id, substring(origin from '^pr-check:(.+)$') AS ref, author_id, title, created_at, id,
         row_number() OVER (PARTITION BY project_id, origin ORDER BY created_at DESC, id) AS newest,
         row_number() OVER (PARTITION BY project_id, origin ORDER BY created_at ASC, id) AS oldest
  FROM sources
  WHERE kind = 'code' AND origin ~ '^pr-check:.+$'
),
todo AS (
  SELECT n.project_id, n.ref, n.title, n.created_at AS last_at, o.created_at AS first_at, o.author_id
  FROM checks n JOIN checks o ON o.project_id = n.project_id AND o.ref = n.ref AND o.oldest = 1
  WHERE n.newest = 1
    AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.project_id = n.project_id
                    AND s.subject_kind = 'pr' AND s.subject_ref = n.ref)
),
numbered AS (
  SELECT t.*, p.key AS pkey,
         coalesce((SELECT max(seq) FROM sessions s WHERE s.project_id = t.project_id), 0)
           + row_number() OVER (PARTITION BY t.project_id ORDER BY t.first_at, t.ref) AS seq
  FROM todo t JOIN projects p ON p.id = t.project_id
)
INSERT INTO sessions (project_id, story_key, subject_kind, subject_ref, title, lifecycle, closed_at, state,
                      seq, key, created_by, updated_by, created_at, updated_at)
SELECT project_id, ref, 'pr', ref, title, 'closed', last_at,
       '{"flow":"pr","mode":"pr","status":"done","agents":{},"artifacts":{}}'::jsonb,
       seq, pkey || '-W' || seq, author_id, author_id, first_at, last_at
FROM numbered;

UPDATE sources src SET session_id = s.id
FROM (SELECT DISTINCT ON (project_id, subject_ref) id, project_id, subject_ref
      FROM sessions WHERE subject_kind = 'pr'
      ORDER BY project_id, subject_ref, created_at DESC, seq DESC) s
WHERE src.session_id IS NULL AND src.kind = 'code' AND src.project_id = s.project_id
  AND src.origin = 'pr-check:' || s.subject_ref;
