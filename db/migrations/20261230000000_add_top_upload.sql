-- migrate:up
-- The upload of each top to YouTube, as for the videos. publish_at is the slot it goes public at, which no video has.
-- upload_session_uri is the resumable upload in progress. youtube_video_id is set, with uploaded_at, as soon as YouTube
-- has the top, so it is never uploaded twice. warning says why it goes out without its thumbnail, if YouTube refused it.
ALTER TABLE tops ADD COLUMN publish_at TIMESTAMPTZ CONSTRAINT tops_publish_at_key UNIQUE;
ALTER TABLE tops ADD COLUMN upload_session_uri TEXT;
ALTER TABLE tops ADD COLUMN youtube_video_id TEXT CONSTRAINT tops_youtube_video_id_key UNIQUE;
ALTER TABLE tops ADD COLUMN thumbnail_set BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE tops ADD COLUMN warning TEXT;
-- After the upload: when YouTube finished processing the top, or why it couldn't, which frees its slot, then when its
-- files were deleted.
ALTER TABLE tops ADD COLUMN processed_at TIMESTAMPTZ;
ALTER TABLE tops ADD COLUMN error TEXT;
ALTER TABLE tops ADD COLUMN cleaned_at TIMESTAMPTZ;
ALTER TABLE tops ADD CONSTRAINT tops_uploaded_check
    CHECK ((uploaded_at IS NULL) = (youtube_video_id IS NULL)
           AND (uploaded_at IS NULL OR (title IS NOT NULL AND (publish_at IS NOT NULL OR error IS NOT NULL))));
ALTER TABLE tops ADD CONSTRAINT tops_processed_check
    CHECK (num_nonnulls(processed_at, error) = 0 OR (num_nonnulls(processed_at, error) = 1 AND uploaded_at IS NOT NULL));
ALTER TABLE tops ADD CONSTRAINT tops_cleaned_check
    CHECK (cleaned_at IS NULL OR num_nonnulls(processed_at, error) = 1);

-- migrate:down
-- Without its publish time, a video could take the slot of a top once this is applied again.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM tops WHERE uploaded_at IS NOT NULL) THEN
        RAISE EXCEPTION 'tops holds tops that are on YouTube, whose uploads rolling back would forget. Keep a copy of '
                        'tops and top_goals, delete them (DELETE FROM tops WHERE uploaded_at IS NOT NULL) and roll '
                        'back again.';
    END IF;
END
$$;

ALTER TABLE tops DROP CONSTRAINT tops_cleaned_check;
ALTER TABLE tops DROP CONSTRAINT tops_processed_check;
ALTER TABLE tops DROP CONSTRAINT tops_uploaded_check;
ALTER TABLE tops DROP COLUMN cleaned_at;
ALTER TABLE tops DROP COLUMN error;
ALTER TABLE tops DROP COLUMN processed_at;
ALTER TABLE tops DROP COLUMN warning;
ALTER TABLE tops DROP COLUMN thumbnail_set;
ALTER TABLE tops DROP COLUMN youtube_video_id;
ALTER TABLE tops DROP COLUMN upload_session_uri;
ALTER TABLE tops DROP COLUMN publish_at;
