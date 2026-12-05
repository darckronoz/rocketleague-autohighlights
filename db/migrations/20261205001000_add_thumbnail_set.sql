-- migrate:up
-- Set by the uploader once YouTube has the video's thumbnail. A match is now uploaded only once YouTube has also
-- processed its video, so its files are no longer needed and the cleaner can delete them.
ALTER TABLE matches ADD COLUMN thumbnail_set BOOLEAN NOT NULL DEFAULT false;

-- Matches uploaded before this wait for the uploader to confirm that YouTube processed their video.
UPDATE matches SET status = 'edited', thumbnail_set = true WHERE status = 'uploaded';

-- migrate:down
UPDATE matches SET status = 'uploaded' WHERE status = 'edited' AND thumbnail_set;

ALTER TABLE matches DROP COLUMN thumbnail_set;
