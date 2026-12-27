-- migrate:up
-- The edited video's file name in folders.edits, null until the editor makes it.
ALTER TABLE tops ADD COLUMN video TEXT
    CONSTRAINT tops_video_check CHECK (video !~ '[/\\]' AND video NOT IN ('', '.', '..'));

-- When the goal starts in the edited video, for its description and chapters. Null for the goals the video doesn't show.
ALTER TABLE top_goals ADD COLUMN start_seconds DOUBLE PRECISION
    CONSTRAINT top_goals_start_seconds_check CHECK (start_seconds >= 0 AND start_seconds < 'Infinity');

-- migrate:down
ALTER TABLE top_goals DROP COLUMN start_seconds;
ALTER TABLE tops DROP COLUMN video;
