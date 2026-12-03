-- Merging an area retires it and records where its content went; suggestions keep the decision note.
ALTER TABLE area_revisions ADD COLUMN merged_into_area_id uuid REFERENCES areas(id);
ALTER TABLE area_suggestions ADD COLUMN decision_note text;
