-- migrate:up
-- The video's title and description on YouTube, written by the metadata job. The checks are YouTube's limits.
ALTER TABLE matches ADD COLUMN video_title TEXT
    CONSTRAINT matches_video_title_check
    CHECK (btrim(video_title) <> '' AND char_length(video_title) <= 100 AND video_title !~ '[<>]');
ALTER TABLE matches ADD COLUMN video_description TEXT
    CONSTRAINT matches_video_description_check
    CHECK (octet_length(video_description) <= 5000 AND video_description !~ '[<>]');

-- Written by the uploader. publish_at is the slot the video goes public at, reserved when its upload starts, so a
-- slot holds one video. upload_session_uri is the resumable upload in progress. youtube_video_id is set as soon as
-- YouTube has the video, so it is never uploaded twice.
ALTER TABLE matches ADD COLUMN publish_at TIMESTAMPTZ CONSTRAINT matches_publish_at_key UNIQUE;
ALTER TABLE matches ADD COLUMN upload_session_uri TEXT;
ALTER TABLE matches ADD COLUMN youtube_video_id TEXT CONSTRAINT matches_youtube_video_id_key UNIQUE;

-- migrate:down
ALTER TABLE matches DROP COLUMN youtube_video_id;
ALTER TABLE matches DROP COLUMN upload_session_uri;
ALTER TABLE matches DROP COLUMN publish_at;
ALTER TABLE matches DROP COLUMN video_description;
ALTER TABLE matches DROP COLUMN video_title;
