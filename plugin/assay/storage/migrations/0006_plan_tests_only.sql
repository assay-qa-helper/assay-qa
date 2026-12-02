-- Plans hold only tests: each set entry becomes the set's current members, at that position, skipping tests already
-- in the plan (first position wins); positions are renumbered.
CREATE TEMP TABLE _plan_flat ON COMMIT DROP AS
SELECT plan_id, test_id, added_by, added_at,
       row_number() OVER (PARTITION BY plan_id ORDER BY position, seq) AS rn
FROM (
  SELECT e.plan_id, e.ref_id AS test_id, e.added_by, e.added_at, e.position, 0 AS seq
  FROM test_plan_entries e WHERE e.kind = 'test'
  UNION ALL
  SELECT e.plan_id, m.test_id, e.added_by, e.added_at, e.position, t.seq
  FROM test_plan_entries e JOIN test_set_members m ON m.set_id = e.ref_id JOIN tests t ON t.id = m.test_id
  WHERE e.kind = 'set'
) x;

CREATE TEMP TABLE _plan_new ON COMMIT DROP AS
SELECT plan_id, test_id, added_by, added_at,
       row_number() OVER (PARTITION BY plan_id ORDER BY rn) AS position
FROM (SELECT DISTINCT ON (plan_id, test_id) * FROM _plan_flat ORDER BY plan_id, test_id, rn) d;

DELETE FROM test_plan_entries;
INSERT INTO test_plan_entries (plan_id, kind, ref_id, position, added_by, added_at)
SELECT plan_id, 'test', test_id, position, added_by, added_at FROM _plan_new;

ALTER TABLE test_plan_entries ADD CONSTRAINT test_plan_entries_tests_only CHECK (kind = 'test');
