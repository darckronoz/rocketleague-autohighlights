-- migrate:up
-- When the scorer last hit the ball before the goal, in seconds counted back from the end of the file, as the clip's
-- other times. The replay is planned from it. Only the scorer's view has it, and it is null if the game missed the hit.
ALTER TABLE top_clips ADD COLUMN hit_to_end DOUBLE PRECISION
    CONSTRAINT top_clips_hit_to_end_check
    CHECK (hit_to_end IS NULL OR (view = 'player' AND '-Infinity' < hit_to_end AND hit_to_end <= goal_to_end));

-- migrate:down
ALTER TABLE top_clips DROP COLUMN hit_to_end;
