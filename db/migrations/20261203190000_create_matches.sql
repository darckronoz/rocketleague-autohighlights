-- migrate:up
CREATE TABLE matches (
    id             BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ballchasing_id UUID        NOT NULL UNIQUE,
    download_url   TEXT        NOT NULL,
    pro_players    TEXT[]      NOT NULL,
    status         TEXT        NOT NULL DEFAULT 'ready'
        CONSTRAINT matches_status_check
        CHECK (status IN ('ready', 'downloaded', 'rendered', 'edited', 'uploaded', 'cleaned')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- migrate:down
DROP TABLE matches;
