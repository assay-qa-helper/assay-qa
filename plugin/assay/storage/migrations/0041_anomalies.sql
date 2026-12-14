-- Anomalies: what the explorer finds odd while it explores (an error, slowness, a passive security sign, something
-- else). One open row per cause within an exploration: seeing the same cause again raises seen_count. `signature` is
-- the cause (category + URL pattern + message pattern), computed by the service; text is redacted before it is
-- stored. The user decides each one: dismissed (with a reason) or bug (linked to the bug drafted from it).
-- anomaly_evidence links the screenshots and excerpts that show it.

CREATE TABLE anomalies (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL,
  seq integer NOT NULL,
  category text NOT NULL CHECK (category IN ('error','slow','security','other')),
  title text NOT NULL CHECK (title <> ''),
  detail text NOT NULL DEFAULT '',
  url text,
  signature text NOT NULL,
  area_id uuid REFERENCES areas(id),
  role text,
  environment text,
  numbers jsonb NOT NULL DEFAULT '{}',
  repro text,
  repeated boolean,  -- true: happened again when the step was repeated; false: seen once; null: not repeated
  seen_count integer NOT NULL DEFAULT 1 CHECK (seen_count >= 1),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','dismissed','bug')),
  decision_note text,
  decided_by uuid REFERENCES users(id),
  decided_at timestamptz,
  bug_id uuid REFERENCES bugs(id),
  exploration_id uuid REFERENCES explorations(id),
  session_id uuid REFERENCES sessions(id),
  source_id uuid REFERENCES sources(id),
  agent_run_id uuid REFERENCES agent_runs(id),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, key),
  UNIQUE (project_id, seq)
);
CREATE UNIQUE INDEX anomalies_one_per_cause ON anomalies (project_id, exploration_id, category, signature)
  WHERE status = 'open' AND exploration_id IS NOT NULL;
CREATE INDEX anomalies_signature ON anomalies (project_id, category, signature);

CREATE TABLE anomaly_evidence (
  anomaly_id uuid NOT NULL REFERENCES anomalies(id),
  evidence_id uuid NOT NULL REFERENCES evidence(id),
  PRIMARY KEY (anomaly_id, evidence_id)
);

-- an anomaly's key can be renumbered by a merge, like every other keyed item
ALTER TABLE key_aliases DROP CONSTRAINT IF EXISTS key_aliases_kind_check;
ALTER TABLE key_aliases ADD CONSTRAINT key_aliases_kind_check
  CHECK (kind IN ('test','area','execution','test_set','test_plan','bug','trial_round','session','artifact','anomaly'));

-- assay_refuse_archived() (0040) with anomalies added to the tables that carry their own project_id and
-- anomaly_evidence to the one-hop children.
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
                       'evidence', 'pair_marks', 'imports', 'tm_links', 'test_reviews',
                       'anomalies') THEN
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
  ELSIF TG_TABLE_NAME = 'anomaly_evidence' THEN
    SELECT project_id INTO pid FROM anomalies WHERE id = r.anomaly_id;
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

DROP TRIGGER IF EXISTS assay_archived_guard ON anomalies;
CREATE TRIGGER assay_archived_guard BEFORE INSERT OR UPDATE OR DELETE ON anomalies
  FOR EACH ROW EXECUTE FUNCTION assay_refuse_archived();
DROP TRIGGER IF EXISTS assay_archived_guard ON anomaly_evidence;
CREATE TRIGGER assay_archived_guard BEFORE INSERT OR UPDATE OR DELETE ON anomaly_evidence
  FOR EACH ROW EXECUTE FUNCTION assay_refuse_archived();
