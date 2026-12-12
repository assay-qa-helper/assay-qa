-- Test-management links: which key in an external test-management tool (Xray, TestRail, Allure TestOps, ...) an Assay
-- test, set, plan or execution was published as. `tool` is the integration catalog's tool name. item_id is the item's
-- id, polymorphic by kind (tests, test_sets, test_plans or executions): no foreign key, like test_plan_entries.ref_id.
-- A key can change (a merge renumbers it) but the id does not, so the link follows the item; reads join back to the
-- item's current key. Republishing the same item updates tool_key and updated_at on its one row. tm_link_versions is
-- the history of the test versions published to the link: one row per (link, version); publishing a version again
-- refreshes published_at.

CREATE TABLE tm_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  tool text NOT NULL CHECK (tool <> ''),
  kind text NOT NULL CHECK (kind IN ('test','set','plan','execution')),
  item_id uuid NOT NULL,
  tool_key text NOT NULL CHECK (tool_key <> ''),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, tool, kind, item_id)
);

CREATE TABLE tm_link_versions (
  link_id uuid NOT NULL REFERENCES tm_links(id),
  version integer NOT NULL CHECK (version >= 1),
  published_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (link_id, version)
);

-- assay_refuse_archived() (0035) with tm_links added to the tables that carry their own project_id and
-- tm_link_versions to the one-hop children.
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
                       'evidence', 'pair_marks', 'imports', 'tm_links') THEN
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
  ELSIF TG_TABLE_NAME = 'tm_link_versions' THEN
    SELECT project_id INTO pid FROM tm_links WHERE id = r.link_id;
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

DROP TRIGGER IF EXISTS assay_archived_guard ON tm_links;
CREATE TRIGGER assay_archived_guard BEFORE INSERT OR UPDATE OR DELETE ON tm_links
  FOR EACH ROW EXECUTE FUNCTION assay_refuse_archived();
DROP TRIGGER IF EXISTS assay_archived_guard ON tm_link_versions;
CREATE TRIGGER assay_archived_guard BEFORE INSERT OR UPDATE OR DELETE ON tm_link_versions
  FOR EACH ROW EXECUTE FUNCTION assay_refuse_archived();
