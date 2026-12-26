-- migrate:up
-- How many times recording a top's goal failed. Past the limit, the goal is dropped.
ALTER TABLE top_goals ADD COLUMN render_attempts INTEGER NOT NULL DEFAULT 0
    CONSTRAINT top_goals_render_attempts_check CHECK (render_attempts >= 0);

-- The clips recorded of a top's goals: one from the scorer's view, with its boost log, and the slow-motion replay. video
-- and boost are file names in folders.renders. The clip plays from start_to_end to stop_to_end, with its goal at
-- goal_to_end, all in seconds counted back from the end of the file: what is before and after isn't to be shown.
CREATE TABLE top_clips (
    event_id      BIGINT           NOT NULL REFERENCES top_goals (event_id) ON DELETE CASCADE,
    view          TEXT             NOT NULL
        CONSTRAINT top_clips_view_check CHECK (view IN ('player', 'replay')),
    video         TEXT             NOT NULL
        CONSTRAINT top_clips_video_check CHECK (video !~ '[/\\]' AND video NOT IN ('', '.', '..')),
    boost         TEXT
        CONSTRAINT top_clips_boost_check CHECK (boost !~ '[/\\]' AND boost NOT IN ('', '.', '..')),
    start_to_end  DOUBLE PRECISION NOT NULL,
    goal_to_end   DOUBLE PRECISION NOT NULL,
    stop_to_end   DOUBLE PRECISION NOT NULL,
    created_at    TIMESTAMPTZ      NOT NULL DEFAULT now(),
    PRIMARY KEY (event_id, view),
    CONSTRAINT top_clips_view_boost_check CHECK ((view = 'player') = (boost IS NOT NULL)),
    CONSTRAINT top_clips_window_check
        CHECK ('-Infinity' < start_to_end AND start_to_end < goal_to_end AND goal_to_end < stop_to_end
               AND stop_to_end <= 0)
);

-- migrate:down
DROP TABLE top_clips;
ALTER TABLE top_goals DROP COLUMN render_attempts;
