-- migrate:up
-- One short per match instead of one per video: a video joins 2 to 4 matches, and each gives its own short. A short
-- belongs to its match, and through it to the video the match is in: a match that leaves its video keeps its short, and
-- one that joins another video later never gets a second one. Every play of a short is a goal of its match.
--
-- Shorts made one per video can't be split per match, so this refuses a table that holds any. None were made before
-- this change.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM shorts) THEN
        RAISE EXCEPTION 'shorts holds shorts made one per video, which can''t be split into one per match. Delete them '
                        '(DELETE FROM shorts) and run the migrations again: their folders stay in folders.shorts.';
    END IF;
END
$$;

ALTER TABLE short_plays DROP CONSTRAINT short_plays_short_id_fkey;
ALTER TABLE shorts DROP COLUMN video_id;
ALTER TABLE shorts ADD COLUMN match_id BIGINT NOT NULL CONSTRAINT shorts_match_id_key UNIQUE REFERENCES matches (id);
ALTER TABLE shorts ADD CONSTRAINT shorts_id_match_id_key UNIQUE (id, match_id);
-- The key names the video the short was picked in and its match: v<video ID>-m<match ID>-<8 hex digits>.
ALTER TABLE shorts DROP CONSTRAINT shorts_short_key_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_short_key_check CHECK (short_key ~ '^v[0-9]+-m[0-9]+-[0-9a-f]{8}$');
-- A play's match is always its short's.
ALTER TABLE short_plays ADD CONSTRAINT short_plays_short_fkey
    FOREIGN KEY (short_id, match_id) REFERENCES shorts (id, match_id) ON DELETE CASCADE;

-- migrate:down
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM shorts) THEN
        RAISE EXCEPTION 'shorts holds shorts made one per match, which can''t be joined into one per video. Delete them '
                        '(DELETE FROM shorts) and roll back again: their folders stay in folders.shorts.';
    END IF;
END
$$;

ALTER TABLE short_plays DROP CONSTRAINT short_plays_short_fkey;
ALTER TABLE shorts DROP CONSTRAINT shorts_short_key_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_short_key_check CHECK (short_key ~ '^v[0-9]+-[0-9a-f]{8}$');
ALTER TABLE shorts DROP CONSTRAINT shorts_id_match_id_key;
ALTER TABLE shorts DROP COLUMN match_id;
ALTER TABLE shorts ADD COLUMN video_id BIGINT NOT NULL CONSTRAINT shorts_video_id_key UNIQUE REFERENCES videos (id);
ALTER TABLE short_plays ADD CONSTRAINT short_plays_short_id_fkey
    FOREIGN KEY (short_id) REFERENCES shorts (id) ON DELETE CASCADE;
