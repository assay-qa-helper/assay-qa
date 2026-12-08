-- A bug can be linked to a run by hand, at any verdict, at a step with a note. The link says who made it.
ALTER TABLE bug_runs
  ADD COLUMN step integer CHECK (step >= 1),
  ADD COLUMN note text,
  ADD COLUMN manual boolean NOT NULL DEFAULT false,
  ADD COLUMN linked_by uuid REFERENCES users(id),
  ADD COLUMN linked_at timestamptz NOT NULL DEFAULT now();

-- One place to read every link between records: the refs table and the older link tables.
-- Same as 0016, except that a bug's run link carries its step.
CREATE OR REPLACE VIEW refs_all AS
  SELECT project_id, from_kind, from_id, from_version, rel, to_kind, to_id, to_version, to_step,
         'refs'::text AS origin
  FROM refs
  UNION ALL
  SELECT q.project_id, 'question', l.question_id, NULL::integer, 'about',
         CASE WHEN l.source_id IS NOT NULL THEN 'source' ELSE 'knowledge' END,
         COALESCE(l.source_id, l.knowledge_item_id), NULL::integer, NULL::integer, 'question_links'
  FROM question_links l JOIN questions q ON q.id = l.question_id
  UNION ALL
  SELECT b.project_id, 'bug', br.bug_id, NULL::integer, 'evidence', 'run', br.run_id, NULL::integer, br.step,
         'bug_runs'
  FROM bug_runs br JOIN bugs b ON b.id = br.bug_id
  UNION ALL
  SELECT b.project_id, 'bug', bt.bug_id, NULL::integer, 'about', 'test', bt.test_id, NULL::integer, NULL::integer,
         'bug_tests'
  FROM bug_tests bt JOIN bugs b ON b.id = bt.bug_id
  UNION ALL
  SELECT t.project_id, 'test', tv.test_id, tv.version, 'verifies', 'knowledge', kr.item_id, kr.version,
         NULL::integer, 'test_version_knowledge'
  FROM test_version_knowledge tvk
  JOIN test_versions tv ON tv.id = tvk.test_version_id JOIN tests t ON t.id = tv.test_id
  JOIN knowledge_revisions kr ON kr.id = tvk.knowledge_revision_id
  UNION ALL
  SELECT s.project_id, 'knowledge', kr.item_id, kr.version, 'evidence', 'source', c.source_id, NULL::integer,
         NULL::integer, 'citations'
  FROM citations c JOIN knowledge_revisions kr ON kr.id = c.revision_id JOIN sources s ON s.id = c.source_id;
