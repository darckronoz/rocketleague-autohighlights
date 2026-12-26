-- migrate:up
-- The "Top 20 goals" videos, numbered in the series from 1. goal_count is how many goals the top has, as set when it was
-- picked. uploaded_at is when YouTube got it: until then no other top is picked, so only one is unfinished.
CREATE TABLE tops (
    id          BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    number      INTEGER     NOT NULL CONSTRAINT tops_number_key UNIQUE
        CONSTRAINT tops_number_check CHECK (number >= 1),
    goal_count  INTEGER     NOT NULL
        CONSTRAINT tops_goal_count_check CHECK (goal_count >= 1),
    uploaded_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX tops_unfinished_key ON tops ((true)) WHERE uploaded_at IS NULL;

-- Every goal picked for a top: those it shows and those left out, which replace the ones dropped. A goal is in one top
-- only, so those left out never come back in a later one. popularity is the scorer's position in the scraper's list of
-- players when the goal was picked, null if they aren't in it. Places aren't stored: the goals not dropped take them in
-- the order of popularity and of what replay_events and matches say of each goal, which never changes.
CREATE TABLE top_goals (
    top_id      BIGINT  NOT NULL REFERENCES tops (id) ON DELETE CASCADE,
    event_id    BIGINT  PRIMARY KEY REFERENCES replay_events (id),
    popularity  INTEGER CONSTRAINT top_goals_popularity_check CHECK (popularity >= 1),
    drop_reason TEXT    CONSTRAINT top_goals_drop_reason_check CHECK (btrim(drop_reason) <> '')
);

CREATE INDEX top_goals_top_id_idx ON top_goals (top_id);

-- migrate:down
-- Without them, goals already on YouTube would enter a top again once this is applied again.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM tops WHERE uploaded_at IS NOT NULL) THEN
        RAISE EXCEPTION 'tops holds tops that are on YouTube, which rolling back would forget. Keep a copy of tops and '
                        'top_goals, delete them (DELETE FROM tops) and roll back again.';
    END IF;
END
$$;

DROP TABLE top_goals;
DROP TABLE tops;
