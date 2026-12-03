-- Confirming an area and changing its exploration safety are user decisions: like other approvals they can carry a
-- note saying where they were made (the local UI records "via: ui"; the CLI leaves it empty).
ALTER TABLE area_revisions ADD COLUMN note text;
