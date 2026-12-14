-- Importing tests from a test-management tool.
-- tests.origin gains 'imported': a test that came from the tool (it runs where a story test runs).
-- sources.kind gains 'tm_snapshot': what the tool answered when a plan was built, kept so every imported test can
-- be traced to what the tool said that day.
-- tm_links remember how a link came about (published by Assay, or imported from the tool) and what the tool said at
-- the last sync: its status, folder, address, a fingerprint of the test's text, and the Assay version that
-- corresponds to it. All null for links made before this migration ("not synced yet").

ALTER TABLE tests DROP CONSTRAINT IF EXISTS tests_origin_check;
ALTER TABLE tests ADD CONSTRAINT tests_origin_check CHECK (origin IN ('story','exploration','imported'));

ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_kind_check;
ALTER TABLE sources ADD CONSTRAINT sources_kind_check
  CHECK (kind IN ('document','issue_snapshot','observation','interview_answer','code','tm_snapshot'));

ALTER TABLE tm_links
  ADD COLUMN origin text NOT NULL DEFAULT 'published' CHECK (origin IN ('published','imported')),
  ADD COLUMN tool_status text,
  ADD COLUMN tool_folder text,
  ADD COLUMN tool_url text,
  ADD COLUMN tool_fingerprint text,
  ADD COLUMN synced_version integer CHECK (synced_version IS NULL OR synced_version >= 1),
  ADD COLUMN synced_at timestamptz,
  ADD COLUMN snapshot_source_id uuid REFERENCES sources(id);
-- One tool key names one Assay test: checked by the service when a link is imported, not by an index, because
-- existing data (two items published to one key by hand, or brought together by a merge) must not block this migration.
CREATE INDEX tm_links_tool_key ON tm_links (project_id, tool, kind, tool_key);
