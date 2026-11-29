-- 0191_browser_login.sql (v10.59, issue 0293 slice 3: the login window)
--
-- browser_sessions.login_token / login_until: while the owner logs in from the settings page, the one random token
-- the API's proxy to the browser's login window (noVNC) answers to, and when that window closes by itself. Both
-- emptied when the login ends; outside a login the proxy answers nothing. New columns only; idempotent.

ALTER TABLE browser_sessions ADD COLUMN IF NOT EXISTS login_token text;
ALTER TABLE browser_sessions ADD COLUMN IF NOT EXISTS login_until timestamptz;
