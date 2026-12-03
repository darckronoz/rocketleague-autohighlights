-- migrate:up
ALTER TABLE matches ADD COLUMN render_attempts INTEGER NOT NULL DEFAULT 0;
-- The pro whose view was rendered, shaped like a pro_players entry.
ALTER TABLE matches ADD COLUMN rendered_player JSONB;

-- migrate:down
ALTER TABLE matches DROP COLUMN rendered_player;
ALTER TABLE matches DROP COLUMN render_attempts;
