-- migrate:up
-- When YouTube got the whole file of a video or a short, so the uploader can count the uploads of the last 24 hours.
-- Null for those uploaded before this, and it stays once YouTube fails to process it: that upload counted too.
ALTER TABLE videos ADD COLUMN uploaded_at TIMESTAMPTZ;

-- The upload of each short to YouTube, as for the videos. publish_at is the slot it goes public at, reserved when its
-- upload starts, so a slot holds one short. upload_session_uri is the resumable upload in progress: the short is still
-- ready then. youtube_video_id is set as soon as YouTube has the short, so it is never uploaded twice.
ALTER TABLE shorts ADD COLUMN publish_at TIMESTAMPTZ CONSTRAINT shorts_publish_at_key UNIQUE;
ALTER TABLE shorts ADD COLUMN upload_session_uri TEXT;
ALTER TABLE shorts ADD COLUMN youtube_video_id TEXT CONSTRAINT shorts_youtube_video_id_key UNIQUE;
ALTER TABLE shorts ADD COLUMN uploaded_at TIMESTAMPTZ;

-- After ready: processing, while YouTube processes the short, then uploaded. Its package stays either way.
ALTER TABLE shorts DROP CONSTRAINT shorts_state_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_state_check
    CHECK (state IN ('pending_render', 'rendered', 'ready', 'processing', 'uploaded', 'failed', 'skipped'));
ALTER TABLE shorts DROP CONSTRAINT shorts_failed_stage_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_failed_stage_check CHECK (failed_stage IN ('render', 'metadata', 'upload'));
ALTER TABLE shorts DROP CONSTRAINT shorts_rendered_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_rendered_check
    CHECK (state NOT IN ('rendered', 'ready', 'processing', 'uploaded')
           OR (video_path IS NOT NULL AND width IS NOT NULL AND height IS NOT NULL AND fps IS NOT NULL
               AND duration_seconds IS NOT NULL AND size_bytes IS NOT NULL));
ALTER TABLE shorts DROP CONSTRAINT shorts_ready_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_ready_check
    CHECK (state NOT IN ('ready', 'processing', 'uploaded') OR (package_path IS NOT NULL AND metadata IS NOT NULL));
ALTER TABLE shorts ADD CONSTRAINT shorts_uploaded_check
    CHECK (state NOT IN ('processing', 'uploaded')
           OR (youtube_video_id IS NOT NULL AND publish_at IS NOT NULL AND uploaded_at IS NOT NULL));

-- migrate:down
-- Without its YouTube ID, a short would be uploaded again once this is applied again.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM shorts WHERE youtube_video_id IS NOT NULL) THEN
        RAISE EXCEPTION 'shorts holds shorts that are on YouTube, which rolling back would forget. Keep a copy of their '
                        'youtube_video_id, delete them (DELETE FROM shorts WHERE youtube_video_id IS NOT NULL) and roll '
                        'back again: their folders stay in folders.shorts.';
    END IF;
END
$$;

UPDATE shorts SET state = 'ready', failed_stage = NULL, error = NULL WHERE failed_stage = 'upload';

ALTER TABLE shorts DROP CONSTRAINT shorts_uploaded_check;
ALTER TABLE shorts DROP CONSTRAINT shorts_ready_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_ready_check
    CHECK (state <> 'ready' OR (package_path IS NOT NULL AND metadata IS NOT NULL));
ALTER TABLE shorts DROP CONSTRAINT shorts_rendered_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_rendered_check
    CHECK (state NOT IN ('rendered', 'ready')
           OR (video_path IS NOT NULL AND width IS NOT NULL AND height IS NOT NULL AND fps IS NOT NULL
               AND duration_seconds IS NOT NULL AND size_bytes IS NOT NULL));
ALTER TABLE shorts DROP CONSTRAINT shorts_failed_stage_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_failed_stage_check CHECK (failed_stage IN ('render', 'metadata'));
ALTER TABLE shorts DROP CONSTRAINT shorts_state_check;
ALTER TABLE shorts ADD CONSTRAINT shorts_state_check
    CHECK (state IN ('pending_render', 'rendered', 'ready', 'failed', 'skipped'));

ALTER TABLE shorts DROP COLUMN uploaded_at;
ALTER TABLE shorts DROP COLUMN youtube_video_id;
ALTER TABLE shorts DROP COLUMN upload_session_uri;
ALTER TABLE shorts DROP COLUMN publish_at;
ALTER TABLE videos DROP COLUMN uploaded_at;
