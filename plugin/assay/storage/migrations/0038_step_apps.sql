-- Test steps may name the app they act on ({"app": "client"} in test_versions.steps). No column changes: the version
-- bump makes clients that predate apps refuse this database cleanly instead of failing on steps they cannot read.
COMMENT ON COLUMN test_versions.steps IS
  'JSON list of steps: action, expected, basis, citation and, when not the default app, app';
