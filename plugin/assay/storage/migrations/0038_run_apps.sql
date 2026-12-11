-- Cross-app runs: which apps a run used, with each app's driver and machine kind (never the machine's name or
-- address: those are personal), and which app each recorded step acted on.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS apps jsonb;
ALTER TABLE run_steps ADD COLUMN IF NOT EXISTS app text;
