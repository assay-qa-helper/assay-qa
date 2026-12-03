-- Confirming or disputing knowledge and answering a question are approvals: like test approvals they can carry a
-- note saying where they were made (the local UI records "via: ui"; the CLI leaves it empty).
ALTER TABLE knowledge_revisions ADD COLUMN note text;
ALTER TABLE questions ADD COLUMN resolution_note text;
