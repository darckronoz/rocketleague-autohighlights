-- migrate:up
ALTER TABLE matches DROP CONSTRAINT matches_status_check;
ALTER TABLE matches ADD CONSTRAINT matches_status_check
    CHECK (status IN ('ready', 'downloaded', 'rendered', 'edited', 'uploaded', 'cleaned', 'failed'));

ALTER TABLE matches ADD COLUMN error TEXT;

CREATE INDEX matches_status_created_at_idx ON matches (status, created_at);

-- migrate:down
DROP INDEX matches_status_created_at_idx;

ALTER TABLE matches DROP COLUMN error;

ALTER TABLE matches DROP CONSTRAINT matches_status_check;
ALTER TABLE matches ADD CONSTRAINT matches_status_check
    CHECK (status IN ('ready', 'downloaded', 'rendered', 'edited', 'uploaded', 'cleaned'));
