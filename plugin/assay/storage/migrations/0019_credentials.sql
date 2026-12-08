-- Credential aliases: what a test needs on the machine, never the values (those stay in the secrets provider).

CREATE TABLE credentials (
  project_id uuid NOT NULL REFERENCES projects(id),
  alias text NOT NULL CHECK (alias ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'),
  type text NOT NULL CHECK (type IN ('login','api_token','api_key','oauth_client','other')),
  description text NOT NULL DEFAULT '',
  purpose text NOT NULL DEFAULT '',
  fields text[] NOT NULL CHECK (cardinality(fields) >= 1),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id, alias)
);
