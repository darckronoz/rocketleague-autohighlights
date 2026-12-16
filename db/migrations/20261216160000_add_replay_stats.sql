-- migrate:up
-- The players' stats in the replay, from ballchasing: {overtime, players: [{platform, platform_id, team, goals, ...}]}.
-- The downloader stores them, and the metadata job writes the video's title and description from them. Matches
-- downloaded before this have none.
ALTER TABLE matches ADD COLUMN replay_stats JSONB
    CONSTRAINT matches_replay_stats_check CHECK (jsonb_typeof(replay_stats) = 'object');

-- migrate:down
ALTER TABLE matches DROP COLUMN replay_stats;
