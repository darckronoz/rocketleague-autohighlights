-- migrate:up
-- How each goal was scored, and its points, for the "Top 20 goals" videos. From the scorer's last touch before the
-- goal: what their car was on, how high its center was, in Unreal units, and how many flip resets they had got in that
-- flight. score_problem says why a goal has no score. A goal saved before this has neither: it was never scored.
ALTER TABLE replay_events ADD COLUMN shot_surface TEXT
    CONSTRAINT replay_events_shot_surface_check CHECK (shot_surface IN ('ground', 'wall', 'air'));
ALTER TABLE replay_events ADD COLUMN shot_height DOUBLE PRECISION
    CONSTRAINT replay_events_shot_height_check CHECK (shot_height > '-Infinity' AND shot_height < 'Infinity');
ALTER TABLE replay_events ADD COLUMN shot_resets INTEGER
    CONSTRAINT replay_events_shot_resets_check CHECK (shot_resets >= 0);
ALTER TABLE replay_events ADD COLUMN points INTEGER
    CONSTRAINT replay_events_points_check CHECK (points >= 1);
ALTER TABLE replay_events ADD COLUMN score_problem TEXT
    CONSTRAINT replay_events_score_problem_check CHECK (btrim(score_problem) <> '');
ALTER TABLE replay_events ADD CONSTRAINT replay_events_score_check
    CHECK ((points IS NULL) = (shot_surface IS NULL)
           AND (points IS NULL) = (shot_height IS NULL)
           AND (points IS NULL) = (shot_resets IS NULL)
           AND (points IS NULL OR (score_problem IS NULL AND scorer_match = 'resolved')));

-- migrate:down
ALTER TABLE replay_events DROP CONSTRAINT replay_events_score_check;
ALTER TABLE replay_events DROP COLUMN score_problem;
ALTER TABLE replay_events DROP COLUMN points;
ALTER TABLE replay_events DROP COLUMN shot_resets;
ALTER TABLE replay_events DROP COLUMN shot_height;
ALTER TABLE replay_events DROP COLUMN shot_surface;
