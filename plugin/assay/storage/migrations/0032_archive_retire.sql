-- Project archive and knowledge retire, enforced by triggers.
--
-- An archived project is read-only: assay_refuse_archived() runs BEFORE INSERT, UPDATE and DELETE on every
-- project-scope table (trigger assay_archived_guard) and raises SQLSTATE AY001 when the row's project is archived. It
-- finds the project through the row's project_id, or through the parent chain written out below for child tables.
-- `projects` itself has no trigger: archiving and unarchiving update it.
-- A retired knowledge item takes no new revision: assay_refuse_retired() on knowledge_revisions raises AY002.
-- Both return early when the transaction set `assay.bypass_guards = 'on'` (restore, which writes a whole project).
--
-- Every later migration that adds a project-scope table installs assay_archived_guard on it and adds its lookup to
-- assay_refuse_archived(); tests/test_archive.py checks both.

ALTER TABLE projects
  ADD COLUMN archived_at timestamptz,
  ADD COLUMN archived_by uuid REFERENCES users(id),
  ADD COLUMN archive_note text;

ALTER TABLE knowledge_items
  ADD COLUMN retired_at timestamptz,
  ADD COLUMN retired_by uuid REFERENCES users(id),
  ADD COLUMN retired_into uuid REFERENCES knowledge_items(id),
  ADD COLUMN retire_note text;

CREATE OR REPLACE FUNCTION assay_guards_bypassed() RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT coalesce(current_setting('assay.bypass_guards', true), '') = 'on'
$$;

CREATE OR REPLACE FUNCTION assay_check_archived(pid uuid) RETURNS void LANGUAGE plpgsql STABLE AS $$
DECLARE
  p record;
BEGIN
  IF pid IS NULL THEN
    RETURN;
  END IF;
  SELECT key, archive_note INTO p FROM projects WHERE id = pid AND archived_at IS NOT NULL;
  IF FOUND THEN
    RAISE EXCEPTION USING ERRCODE = 'AY001',
      MESSAGE = format('project %s is archived (%s); unarchive it with: assay project unarchive %s',
                       p.key, coalesce(p.archive_note, 'no note'), p.key);
  END IF;
END
$$;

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
                       'evidence') THEN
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

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    -- tables with their own project_id
    'sessions', 'agent_runs', 'sources', 'areas', 'knowledge_items', 'questions', 'tests', 'explorations',
    'frontier_entries', 'test_sets', 'test_plans', 'executions', 'area_suggestions', 'bugs', 'trial_rounds', 'refs',
    'credentials', 'artifacts', 'key_aliases', 'flag_states', 'evidence',
    -- children
    'area_revisions', 'knowledge_revisions', 'citations', 'question_links', 'test_versions', 'test_version_knowledge',
    'runs', 'run_steps', 'bug_runs', 'bug_tests', 'test_areas', 'test_area_events', 'test_set_members',
    'test_plan_entries', 'test_plan_links', 'execution_items', 'execution_plans', 'trial_round_tests',
    'frontier_sources', 'session_events', 'artifact_versions', 'artifact_posts',
    -- polymorphic, doubly keyed, evidence bytes
    'approvals', 'gate_approvals', 'evidence_blobs', 'evidence_blob_chunks'
  ] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS assay_archived_guard ON %I', t);
    EXECUTE format('CREATE TRIGGER assay_archived_guard BEFORE INSERT OR UPDATE OR DELETE ON %I '
                   'FOR EACH ROW EXECUTE FUNCTION assay_refuse_archived()', t);
  END LOOP;
END
$$;

CREATE OR REPLACE FUNCTION assay_refuse_retired() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  i record;
BEGIN
  IF assay_guards_bypassed() THEN
    RETURN NEW;
  END IF;
  SELECT id, retire_note INTO i FROM knowledge_items WHERE id = NEW.item_id AND retired_at IS NOT NULL;
  IF FOUND THEN
    RAISE EXCEPTION USING ERRCODE = 'AY002',
      MESSAGE = format('knowledge item %s is retired (%s); unretire it with: assay kb unretire %s',
                       i.id, coalesce(i.retire_note, 'no note'), i.id);
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS assay_retired_guard ON knowledge_revisions;
CREATE TRIGGER assay_retired_guard BEFORE INSERT ON knowledge_revisions
  FOR EACH ROW EXECUTE FUNCTION assay_refuse_retired();

-- Current knowledge leaves retired items out (the history and item pages read revisions directly).
CREATE OR REPLACE VIEW knowledge_current AS
  SELECT DISTINCT ON (r.item_id) r.* FROM knowledge_revisions r
   WHERE NOT r.pending
     AND NOT EXISTS (SELECT 1 FROM knowledge_items i WHERE i.id = r.item_id AND i.retired_at IS NOT NULL)
   ORDER BY r.item_id, r.version DESC;
