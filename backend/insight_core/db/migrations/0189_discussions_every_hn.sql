-- Every young Hacker News post gets its thread read (owner 2026-11-29), not only News rows, tracks and opened posts:
-- such a thread is wanted_by 'hn'.
ALTER TABLE discussion_threads DROP CONSTRAINT IF EXISTS discussion_threads_wanted_by_check;
ALTER TABLE discussion_threads ADD CONSTRAINT discussion_threads_wanted_by_check
    CHECK (wanted_by IN ('reader', 'news', 'track', 'hn'));
