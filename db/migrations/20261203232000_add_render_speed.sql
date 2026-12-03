-- migrate:up
-- How many times faster than normal the replay played while it was recorded. The editor slows the video back down.
ALTER TABLE matches ADD COLUMN render_speed SMALLINT NOT NULL DEFAULT 1
    CONSTRAINT matches_render_speed_check CHECK (render_speed >= 1);

-- migrate:down
ALTER TABLE matches DROP COLUMN render_speed;
