-- A standalone execution belongs to a single plain official run: finishing the run finishes it, and runs
-- cannot be started into it with --execution.
ALTER TABLE executions ADD COLUMN standalone boolean NOT NULL DEFAULT false;

-- The runs wrapped by 0004, and plain runs' own executions made since (one item, titled after its test, no
-- session: start_execution always opens one).
UPDATE executions e SET standalone = true
WHERE e.parent_execution_id IS NULL
  AND (e.title LIKE '% (before executions)'
       OR (NOT EXISTS (SELECT 1 FROM sessions s WHERE s.story_key = e.key)
           AND e.title = (SELECT 'Run of ' || t.key FROM execution_items i JOIN tests t ON t.id = i.test_id
                          WHERE i.execution_id = e.id AND i.position = 1)
           AND (SELECT count(*) FROM execution_items i WHERE i.execution_id = e.id) = 1));
