-- 0188_track_places_moved.sql (v10.55: a track page is built again only when its placement moved)
--
-- mx_track_places_state.moved_at: when the track's kept placement last changed (a row of mx_track_places written or
-- deleted, or its calibration changed). placed_at stays when it was last placed (the refresh's gap reads it); the
-- track page's stamp reads moved_at (tracks.page_inputs): a placement that changed nothing no longer builds every
-- track page again (every ~5 minutes on production, 2026-11-27). Mark X tables only; nothing deleted. Idempotent.

ALTER TABLE mx_track_places_state ADD COLUMN IF NOT EXISTS moved_at timestamptz;
UPDATE mx_track_places_state SET moved_at = placed_at WHERE moved_at IS NULL;
ALTER TABLE mx_track_places_state ALTER COLUMN moved_at SET DEFAULT now();
ALTER TABLE mx_track_places_state ALTER COLUMN moved_at SET NOT NULL;
