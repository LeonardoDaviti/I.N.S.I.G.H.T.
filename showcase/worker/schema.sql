-- The Showcase's D1 database (0284): outbound clicks and feedback, nothing personal (no address, no agent, no cookie).
CREATE TABLE IF NOT EXISTS clicks (at TEXT NOT NULL, url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS feedback (at TEXT NOT NULL, text TEXT NOT NULL);
