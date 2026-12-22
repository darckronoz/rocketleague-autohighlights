-- migrate:up
-- Every player of the replay, as platform:id, sorted: the scraper tells by them that private matches are of one
-- matchup, and that two replays with other rocket_league_ids are of one game. Null for the replays saved before this,
-- and for those with a player ballchasing lists without a platform ID.
ALTER TABLE matches ADD COLUMN player_accounts TEXT[]
    CONSTRAINT matches_player_accounts_check
    CHECK (cardinality(player_accounts) > 0 AND array_position(player_accounts, NULL) IS NULL);
CREATE INDEX matches_player_accounts_idx ON matches (player_accounts);

-- migrate:down
DROP INDEX matches_player_accounts_idx;
ALTER TABLE matches DROP COLUMN player_accounts;
