-- 0190_browser_sessions.sql (v10.59, issue 0293: the browser service's sessions)
--
-- browser_sessions: one row per site read through the owner's own browser session (Reddit first), written by the
-- kind's rounds: whether the session is logged in and as whom, when that was checked, how many days its login
-- cookie has left, the last error, and until when the site is paused (the service paused it after a 429, a 403 or
-- a challenge, or its day's actions are spent). A logged-out row stops the site's rounds until the owner logs in
-- again. The new full-text outcome "challenged" lives in posts.metadata (no column). New table only; idempotent.

CREATE TABLE IF NOT EXISTS browser_sessions (
    site text PRIMARY KEY,
    logged_in boolean NOT NULL DEFAULT false,
    account text,
    checked_at timestamptz,
    cookie_days_left real,
    last_error text,
    paused_until timestamptz,
    pause_reason text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
