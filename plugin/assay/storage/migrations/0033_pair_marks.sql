-- Pair marks: a flag on a pair of knowledge items (or tests) for a human to resolve, "possible duplicate" or "possible
-- contradiction". It never changes either item. One row per pair, ever (a dismissed pair is never raised again), so
-- a_id < b_id gives a pair one spelling. (The table is `pair_marks`: "marks" already means a test's obsolete and
-- needs-change marks.) a_id and b_id are polymorphic (knowledge_items or tests by subject_kind): no foreign key.
-- import_id names the import that raised the mark (the imports table comes later).

CREATE TABLE pair_marks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  subject_kind text NOT NULL CHECK (subject_kind IN ('knowledge','test')),
  a_id uuid NOT NULL,
  b_id uuid NOT NULL,
  label text NOT NULL CHECK (label IN ('possible_duplicate','possible_contradiction')),
  score real,
  method text,
  reason text,
  origin text NOT NULL CHECK (origin IN ('kb_check','import','agent','user')),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','dismissed','closed')),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  session_id uuid REFERENCES sessions(id),
  agent_run_id uuid REFERENCES agent_runs(id),
  import_id uuid,
  relabelled_by uuid REFERENCES users(id),
  relabelled_at timestamptz,
  decided_by uuid REFERENCES users(id),
  decided_at timestamptz,
  decision_note text,
  UNIQUE (subject_kind, a_id, b_id),
  CHECK (a_id < b_id)
);
CREATE INDEX pair_marks_project_status ON pair_marks (project_id, status);

-- assay_refuse_archived() (0032) with pair_marks added to the tables that carry their own project_id.
CREATE OR REPLACE FUNCTION assay_refuse_archived() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  r record;
  pid uuid;
BEGIN
  IF assay_guards_bypassed() THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;

  IF TG_TABLE_NAME IN ('sessions', 'agent_runs', 'sources', 'areas', 'knowledge_items', 'questions', 'tests',
                       'explorations', 'frontier_entries', 'test_sets', 'test_plans', 'executions', 'area_suggestions',
                       'bugs', 'trial_rounds', 'refs', 'credentials', 'artifacts', 'key_aliases', 'flag_states',
                       'evidence', 'pair_marks') THEN
    pid := r.project_id;
    IF TG_OP = 'UPDATE' AND OLD.project_id IS DISTINCT FROM NEW.project_id THEN
      PERFORM assay_check_archived(OLD.project_id);
    END IF;
  -- one hop
  ELSIF TG_TABLE_NAME = 'area_revisions' THEN
    SELECT project_id INTO pid FROM areas WHERE id = r.area_id;
  ELSIF TG_TABLE_NAME = 'knowledge_revisions' THEN
    SELECT project_id INTO pid FROM knowledge_items WHERE id = r.item_id;
  ELSIF TG_TABLE_NAME = 'question_links' THEN
    SELECT project_id INTO pid FROM questions WHERE id = r.question_id;
  ELSIF TG_TABLE_NAME = 'test_versions' THEN
    SELECT project_id INTO pid FROM tests WHERE id = r.test_id;
  ELSIF TG_TABLE_NAME IN ('bug_runs', 'bug_tests') THEN
    SELECT project_id INTO pid FROM bugs WHERE id = r.bug_id;
  ELSIF TG_TABLE_NAME IN ('test_areas', 'test_area_events') THEN
    SELECT project_id INTO pid FROM tests WHERE id = r.test_id;
  ELSIF TG_TABLE_NAME = 'test_set_members' THEN
    SELECT project_id INTO pid FROM test_sets WHERE id = r.set_id;
  ELSIF TG_TABLE_NAME IN ('test_plan_entries', 'test_plan_links') THEN
    SELECT project_id INTO pid FROM test_plans WHERE id = r.plan_id;
  ELSIF TG_TABLE_NAME IN ('execution_items', 'execution_plans') THEN
    SELECT project_id INTO pid FROM executions WHERE id = r.execution_id;
  ELSIF TG_TABLE_NAME = 'trial_round_tests' THEN
    SELECT project_id INTO pid FROM trial_rounds WHERE id = r.round_id;
  ELSIF TG_TABLE_NAME = 'frontier_sources' THEN
    SELECT project_id INTO pid FROM frontier_entries WHERE id = r.entry_id;
  ELSIF TG_TABLE_NAME = 'session_events' THEN
    SELECT project_id INTO pid FROM sessions WHERE id = r.session_id;
  ELSIF TG_TABLE_NAME = 'artifact_versions' THEN
    SELECT project_id INTO pid FROM artifacts WHERE id = r.artifact_id;
  -- two hops and more
  ELSIF TG_TABLE_NAME = 'citations' THEN
    SELECT i.project_id INTO pid FROM knowledge_revisions v JOIN knowledge_items i ON i.id = v.item_id
     WHERE v.id = r.revision_id;
  ELSIF TG_TABLE_NAME IN ('test_version_knowledge', 'runs') THEN
    SELECT t.project_id INTO pid FROM test_versions v JOIN tests t ON t.id = v.test_id WHERE v.id = r.test_version_id;
  ELSIF TG_TABLE_NAME = 'run_steps' THEN
    SELECT t.project_id INTO pid FROM runs u JOIN test_versions v ON v.id = u.test_version_id
      JOIN tests t ON t.id = v.test_id WHERE u.id = r.run_id;
  ELSIF TG_TABLE_NAME = 'artifact_posts' THEN
    SELECT a.project_id INTO pid FROM artifact_versions v JOIN artifacts a ON a.id = v.artifact_id
     WHERE v.id = r.artifact_version_id;
  -- polymorphic and doubly keyed
  ELSIF TG_TABLE_NAME = 'approvals' THEN
    -- subject_id is a test_versions id ('test_version') or an areas id ('area_action_policy', 'area_review')
    SELECT t.project_id INTO pid FROM test_versions v JOIN tests t ON t.id = v.test_id WHERE v.id = r.subject_id;
    IF pid IS NULL THEN
      SELECT project_id INTO pid FROM areas WHERE id = r.subject_id;
    END IF;
  ELSIF TG_TABLE_NAME = 'gate_approvals' THEN
    SELECT project_id INTO pid FROM sessions WHERE id = r.session_id;
    IF pid IS NULL THEN
      SELECT project_id INTO pid FROM explorations WHERE id = r.exploration_id;
    END IF;
  -- evidence bytes are shared by content: new bytes belong to no project yet (the evidence row that uses them is
  -- guarded); changing or removing bytes an archived project's evidence uses is refused
  ELSIF TG_TABLE_NAME IN ('evidence_blobs', 'evidence_blob_chunks') THEN
    IF TG_OP = 'INSERT' THEN
      RETURN NEW;
    END IF;
    SELECT e.project_id INTO pid FROM evidence e JOIN projects p ON p.id = e.project_id
     WHERE e.sha256 = r.sha256 AND p.archived_at IS NOT NULL LIMIT 1;
  ELSE
    RAISE EXCEPTION 'assay_refuse_archived(): no project lookup for table %', TG_TABLE_NAME;
  END IF;

  PERFORM assay_check_archived(pid);
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS assay_archived_guard ON pair_marks;
CREATE TRIGGER assay_archived_guard BEFORE INSERT OR UPDATE OR DELETE ON pair_marks
  FOR EACH ROW EXECUTE FUNCTION assay_refuse_archived();
