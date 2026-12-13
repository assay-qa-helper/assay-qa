-- login_totp: a login whose second factor is an authenticator app (fields username, password, totp).
ALTER TABLE credentials DROP CONSTRAINT credentials_type_check;
ALTER TABLE credentials ADD CONSTRAINT credentials_type_check
  CHECK (type IN ('login','login_totp','api_token','api_key','oauth_client','other'));
