-- Per-database facts (not bundled: every database keeps its own). db_uid names this database in a bundle's manifest.
CREATE TABLE IF NOT EXISTS assay_meta (
  key text PRIMARY KEY,
  value text NOT NULL
);

INSERT INTO assay_meta (key, value) VALUES ('db_uid', gen_random_uuid()::text) ON CONFLICT DO NOTHING;
