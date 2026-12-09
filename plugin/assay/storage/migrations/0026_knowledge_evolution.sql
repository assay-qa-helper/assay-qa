-- Knowledge evolution: every revision says how it is known (basis), may wait as a pending proposal, records the
-- decision made on it, and may be planned for a story that is not yet shipped. "Current" is the latest revision that
-- is not pending (view knowledge_current).
-- Written to be re-runnable: every step only touches what is not done yet.

ALTER TABLE knowledge_revisions
  ADD COLUMN IF NOT EXISTS basis text CHECK (basis IN ('documented','answered','observed','inferred')),
  ADD COLUMN IF NOT EXISTS pending boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS decided_by uuid REFERENCES users(id),
  ADD COLUMN IF NOT EXISTS decided_at timestamptz,
  ADD COLUMN IF NOT EXISTS decision_note text,
  ADD COLUMN IF NOT EXISTS planned_for text,
  ADD COLUMN IF NOT EXISTS planned_when text,
  ADD COLUMN IF NOT EXISTS planned_flag text,
  ADD COLUMN IF NOT EXISTS planned_removal boolean NOT NULL DEFAULT false;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'knowledge_planned_is_pending'
                 AND conrelid = 'knowledge_revisions'::regclass) THEN
    ALTER TABLE knowledge_revisions ADD CONSTRAINT knowledge_planned_is_pending
      CHECK ((planned_for IS NULL OR pending) AND (planned_flag IS NULL OR planned_for IS NOT NULL));
  END IF;
END $$;

-- A legacy proposed revision that changed a confirmed rule's content, with no later non-pending revision, becomes
-- a pending proposal next to the confirmed rule. Only rows not backfilled yet (basis IS NULL) are looked at.
-- Repeated until stable, because a revision is only the latest when the later ones have become pending.
-- A proposed revision that restates the confirmed content (a status-only change) is not pending and stays current;
-- a later content change then waits beside it, based on the current revision (v1 confirmed, v2 same text, v3 new
-- text: v3 pending, v2 current).
DO $$ BEGIN
  LOOP
    UPDATE knowledge_revisions r SET pending = true
    WHERE r.basis IS NULL AND r.status = 'proposed' AND NOT r.pending
      AND EXISTS (
        SELECT 1 FROM knowledge_revisions c
        WHERE c.item_id = r.item_id AND c.status = 'confirmed' AND c.version < r.version
          AND c.version = (SELECT max(c2.version) FROM knowledge_revisions c2
                           WHERE c2.item_id = r.item_id AND c2.status = 'confirmed' AND c2.version < r.version)
          AND (c.title, c.body, c.structured,
               (SELECT coalesce(array_agg(x.source_id::text || '|' || x.quote ORDER BY x.source_id::text || '|' || x.quote), '{}')
                  FROM citations x WHERE x.revision_id = c.id))
              IS DISTINCT FROM
              (r.title, r.body, r.structured,
               (SELECT coalesce(array_agg(y.source_id::text || '|' || y.quote ORDER BY y.source_id::text || '|' || y.quote), '{}')
                  FROM citations y WHERE y.revision_id = r.id)))
      AND NOT EXISTS (SELECT 1 FROM knowledge_revisions l
                      WHERE l.item_id = r.item_id AND l.version > r.version AND NOT l.pending);
    EXIT WHEN NOT FOUND;
  END LOOP;
END $$;

-- Basis backfill.
UPDATE knowledge_revisions SET basis = 'documented' WHERE basis IS NULL AND status = 'confirmed';
UPDATE knowledge_revisions r SET basis = 'observed'
WHERE r.basis IS NULL AND r.status = 'proposed'
  AND EXISTS (SELECT 1 FROM citations c JOIN sources s ON s.id = c.source_id
              WHERE c.revision_id = r.id AND s.kind = 'observation');
UPDATE knowledge_revisions SET basis = 'inferred' WHERE basis IS NULL AND status = 'proposed';
-- A dispute keeps the basis of the revision it supersedes (followed through chains of disputes), else inferred.
DO $$ BEGIN
  LOOP
    UPDATE knowledge_revisions r SET basis = sr.basis
    FROM knowledge_revisions sr
    WHERE r.basis IS NULL AND r.status = 'disputed' AND sr.id = r.supersedes AND sr.basis IS NOT NULL;
    EXIT WHEN NOT FOUND;
  END LOOP;
END $$;
UPDATE knowledge_revisions SET basis = 'inferred' WHERE basis IS NULL AND status = 'disputed';

CREATE OR REPLACE VIEW knowledge_current AS
  SELECT DISTINCT ON (item_id) * FROM knowledge_revisions WHERE NOT pending ORDER BY item_id, version DESC;

ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS artifacts_kind_check;
ALTER TABLE artifacts ADD CONSTRAINT artifacts_kind_check CHECK (kind IN ('analysis','grooming','test_design','review',
  'coverage','pr_check','handoff_spec','execution_report','exploration_report','note','kb_check'));

DO $$ BEGIN CREATE EXTENSION IF NOT EXISTS pg_trgm; EXCEPTION WHEN others THEN NULL; END $$;
