-- migrate:up
-- Every player of the rendered replay, in the game's order: {name, team, pov}. The name is the in-game one and
-- pov marks the player whose view was recorded.
ALTER TABLE matches ADD COLUMN replay_players JSONB
    CONSTRAINT matches_replay_players_check CHECK (jsonb_typeof(replay_players) = 'array');

-- migrate:down
ALTER TABLE matches DROP COLUMN replay_players;
