-- 0193_cadence_median.sql (Stealth v10.67, 0301: the usual gap is a median)
--
-- Recomputes every source's cadence once with the new rule, so a daily publisher that one old evergreen item had
-- pushed to the 21-day cap is polled at its own pace from the deploy on, not after the next daily refresh. A literal
-- copy of FetchStateRepository.refresh_cadence (window 20 moments, a moment = times within 60 s, 3 samples, tier
-- boundaries 12h / 7d); test_repo_fetch_state pins the two together. Writes only the sources' cadence columns (one
-- row per source); no post is touched. The same statement the scheduler runs every day.
WITH stamps AS (
    SELECT DISTINCT source_id, published_at
    FROM posts
    WHERE published_at IS NOT NULL
), moments AS (
    SELECT source_id, published_at,
           EXTRACT(EPOCH FROM (published_at
                               - lag(published_at) OVER (PARTITION BY source_id ORDER BY published_at))) AS since
    FROM stamps
), ranked AS (
    SELECT source_id, published_at,
           row_number() OVER (PARTITION BY source_id ORDER BY published_at DESC) AS rn
    FROM moments
    WHERE since IS NULL OR since > 60
), steps AS (
    SELECT source_id,
           EXTRACT(EPOCH FROM (published_at
                               - lag(published_at) OVER (PARTITION BY source_id ORDER BY published_at))) AS step
    FROM ranked
    WHERE rn <= 20
), agg AS (
    SELECT source_id,
           count(*)::int AS samples,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY step) AS gap
    FROM steps
    GROUP BY source_id
), target AS (
    SELECT s2.id,
           COALESCE(a.samples, 0) AS samples,
           CASE WHEN COALESCE(a.samples, 0) >= 3 THEN a.gap END AS gap
    FROM sources s2
    LEFT JOIN agg a ON a.source_id = s2.id
    WHERE TRUE
)
UPDATE sources s SET
    cadence_sample_size = t.samples,
    mean_gap_seconds = t.gap,
    cadence_tier = CASE
        WHEN t.gap IS NULL THEN 'unknown'
        WHEN t.gap < 43200 THEN 'fast'
        WHEN t.gap <= 604800 THEN 'medium'
        ELSE 'slow'
    END,
    cadence_computed_at = now()
FROM target t
WHERE s.id = t.id;
