-- migrate:up
-- pro_players becomes a JSONB array of {name, platform, platform_id, team, mvp, on_winning_team}.
-- Postgres does not allow a subquery in ALTER COLUMN ... USING, so the column is rebuilt.
ALTER TABLE matches ADD COLUMN pro_players_new JSONB;

UPDATE matches
SET pro_players_new = COALESCE(
    (SELECT jsonb_agg(jsonb_build_object('name', name) ORDER BY position)
     FROM unnest(pro_players) WITH ORDINALITY AS players(name, position)),
    '[]'::jsonb
);

ALTER TABLE matches DROP COLUMN pro_players;
ALTER TABLE matches RENAME COLUMN pro_players_new TO pro_players;
ALTER TABLE matches ALTER COLUMN pro_players SET NOT NULL;
ALTER TABLE matches ADD CONSTRAINT matches_pro_players_check CHECK (jsonb_typeof(pro_players) = 'array');

-- Without platform IDs the renderer cannot find the pro in the replay.
UPDATE matches
SET status = 'failed', error = 'Scraped without pro player platform IDs'
WHERE status IN ('ready', 'downloaded');

-- migrate:down
-- Matches the up migration set to failed stay failed.
ALTER TABLE matches ADD COLUMN pro_players_old TEXT[];

UPDATE matches
SET pro_players_old = ARRAY(
    SELECT player ->> 'name'
    FROM jsonb_array_elements(pro_players) WITH ORDINALITY AS players(player, position)
    ORDER BY position
);

ALTER TABLE matches DROP COLUMN pro_players;
ALTER TABLE matches RENAME COLUMN pro_players_old TO pro_players;
ALTER TABLE matches ALTER COLUMN pro_players SET NOT NULL;
