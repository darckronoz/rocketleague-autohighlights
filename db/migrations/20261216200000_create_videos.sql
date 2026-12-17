-- migrate:up
-- A video joins several matches of one player. Until now each match was its own video, so what belongs to the video
-- moves here from matches. player is {name, platform, platform_id}. The title and description checks are YouTube's
-- limits.
CREATE TABLE videos (
    id                 BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    player             JSONB       NOT NULL
        CONSTRAINT videos_player_check CHECK (jsonb_typeof(player) = 'object'),
    status             TEXT        NOT NULL DEFAULT 'assembling'
        CONSTRAINT videos_status_check
        CHECK (status IN ('assembling', 'incomplete', 'waiting_for_user', 'edited', 'uploaded', 'cleaned', 'failed')),
    error              TEXT,
    warning            TEXT,
    title              TEXT
        CONSTRAINT videos_title_check
        CHECK (btrim(title) <> '' AND char_length(title) <= 100 AND title !~ '[<>]'),
    description        TEXT
        CONSTRAINT videos_description_check
        CHECK (octet_length(description) <= 5000 AND description !~ '[<>]'),
    publish_at         TIMESTAMPTZ CONSTRAINT videos_publish_at_key UNIQUE,
    upload_session_uri TEXT,
    youtube_video_id   TEXT        CONSTRAINT videos_youtube_video_id_key UNIQUE,
    thumbnail_set      BOOLEAN     NOT NULL DEFAULT false,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The edited video and the thumbnail of each video, as match_files holds the replay and the render of each match.
CREATE TABLE video_files (
    video_id   BIGINT      NOT NULL REFERENCES videos (id) ON DELETE CASCADE,
    folder     TEXT        NOT NULL
        CONSTRAINT video_files_folder_check CHECK (folder IN ('edits', 'thumbnails')),
    name       TEXT        NOT NULL
        CONSTRAINT video_files_name_check CHECK (name !~ '[/\\]' AND name NOT IN ('', '.', '..')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (video_id, folder, name)
);

-- video_id is null while no video uses the match. The rest is what ballchasing lists about a replay, so the scraper
-- can choose the matches of a video before any is downloaded. Two replays of the same game, uploaded by two players,
-- share their rocket_league_id. The matches scraped before this have none of it until the scraper sees them again.
ALTER TABLE matches ADD COLUMN video_id BIGINT CONSTRAINT matches_video_id_fkey REFERENCES videos (id);
ALTER TABLE matches ADD COLUMN duration_seconds INTEGER;
ALTER TABLE matches ADD COLUMN played_at TIMESTAMPTZ;
ALTER TABLE matches ADD COLUMN season INTEGER;
ALTER TABLE matches ADD COLUMN playlist TEXT;
ALTER TABLE matches ADD COLUMN rocket_league_id TEXT;

-- Each match on YouTube becomes a video of one match.
INSERT INTO videos (player, status, error, warning, title, description, publish_at, upload_session_uri,
                    youtube_video_id, thumbnail_set, created_at)
SELECT jsonb_build_object('name', COALESCE(player ->> 'name', ''), 'platform', player -> 'platform',
                          'platform_id', player -> 'platform_id'),
       status, error, warning, video_title, video_description, publish_at, upload_session_uri, youtube_video_id,
       thumbnail_set, created_at
FROM matches, LATERAL (SELECT COALESCE(rendered_player, pro_players -> 0, '{}'::jsonb) AS player) AS pov
WHERE youtube_video_id IS NOT NULL
ORDER BY created_at, matches.id;

ALTER TABLE matches DROP CONSTRAINT matches_waiting_for_user_check;
ALTER TABLE matches DROP CONSTRAINT matches_status_check;

UPDATE matches SET video_id = videos.id, status = 'rendered', error = NULL
FROM videos
WHERE videos.youtube_video_id = matches.youtube_video_id;

-- The matches in progress wait to be part of a longer video. The cleaner deletes their files.
UPDATE matches SET status = 'pending', error = NULL, render_attempts = 0
WHERE video_id IS NULL AND status <> 'failed';

INSERT INTO video_files (video_id, folder, name, created_at)
SELECT matches.video_id, match_files.folder, match_files.name, match_files.created_at
FROM match_files JOIN matches ON matches.id = match_files.match_id
WHERE matches.video_id IS NOT NULL AND match_files.folder IN ('edits', 'thumbnails');

DELETE FROM match_files USING matches
WHERE matches.id = match_files.match_id AND matches.video_id IS NOT NULL
  AND match_files.folder IN ('edits', 'thumbnails');

-- pending: no video uses it yet. A match goes no further than rendered: from there its video's status says how far it
-- got. A failed match leaves its video.
ALTER TABLE matches ADD CONSTRAINT matches_status_check
    CHECK (status IN ('pending', 'ready', 'downloaded', 'rendered', 'failed'));
ALTER TABLE matches ALTER COLUMN status SET DEFAULT 'pending';
ALTER TABLE matches ADD CONSTRAINT matches_video_id_check
    CHECK ((status IN ('pending', 'failed')) = (video_id IS NULL));

CREATE INDEX matches_video_id_idx ON matches (video_id);
CREATE INDEX matches_rocket_league_id_idx ON matches (rocket_league_id);

ALTER TABLE matches DROP COLUMN resume_status;
ALTER TABLE matches DROP COLUMN rendered_player;
ALTER TABLE matches DROP COLUMN warning;
ALTER TABLE matches DROP COLUMN video_title;
ALTER TABLE matches DROP COLUMN video_description;
ALTER TABLE matches DROP COLUMN publish_at;
ALTER TABLE matches DROP COLUMN upload_session_uri;
ALTER TABLE matches DROP COLUMN youtube_video_id;
ALTER TABLE matches DROP COLUMN thumbnail_set;

-- migrate:down
-- A match can hold one video, so a long video goes to the first of its matches. The matches of a video that is not on
-- YouTube keep their own status, to become a video each.
ALTER TABLE matches ADD COLUMN rendered_player JSONB;
ALTER TABLE matches ADD COLUMN warning TEXT;
ALTER TABLE matches ADD COLUMN resume_status TEXT
    CONSTRAINT matches_resume_status_check CHECK (resume_status IN ('ready', 'downloaded', 'rendered', 'edited'));
ALTER TABLE matches ADD COLUMN video_title TEXT
    CONSTRAINT matches_video_title_check
    CHECK (btrim(video_title) <> '' AND char_length(video_title) <= 100 AND video_title !~ '[<>]');
ALTER TABLE matches ADD COLUMN video_description TEXT
    CONSTRAINT matches_video_description_check
    CHECK (octet_length(video_description) <= 5000 AND video_description !~ '[<>]');
ALTER TABLE matches ADD COLUMN publish_at TIMESTAMPTZ CONSTRAINT matches_publish_at_key UNIQUE;
ALTER TABLE matches ADD COLUMN upload_session_uri TEXT;
ALTER TABLE matches ADD COLUMN youtube_video_id TEXT CONSTRAINT matches_youtube_video_id_key UNIQUE;
ALTER TABLE matches ADD COLUMN thumbnail_set BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE matches DROP CONSTRAINT matches_video_id_check;
ALTER TABLE matches DROP CONSTRAINT matches_status_check;

UPDATE matches SET rendered_player = COALESCE(
    (SELECT pro FROM jsonb_array_elements(matches.pro_players) AS pro
     WHERE pro ->> 'platform' = videos.player ->> 'platform' AND pro ->> 'platform_id' = videos.player ->> 'platform_id'
     LIMIT 1),
    videos.player)
FROM videos
WHERE videos.id = matches.video_id AND matches.status = 'rendered';

-- Uploaded, as far as the other matches of a long video go: YouTube has it, so their files can go.
UPDATE matches SET status = CASE videos.status WHEN 'edited' THEN 'uploaded' ELSE videos.status END,
                   error = videos.error
FROM videos
WHERE videos.id = matches.video_id AND videos.youtube_video_id IS NOT NULL;

UPDATE matches
SET status = videos.status, warning = videos.warning, video_title = videos.title,
    video_description = videos.description, publish_at = videos.publish_at,
    upload_session_uri = videos.upload_session_uri, youtube_video_id = videos.youtube_video_id,
    thumbnail_set = videos.thumbnail_set
FROM videos
WHERE videos.youtube_video_id IS NOT NULL
  AND matches.id = (SELECT min(id) FROM matches AS used WHERE used.video_id = videos.id);

INSERT INTO match_files (match_id, folder, name, created_at)
SELECT (SELECT min(id) FROM matches WHERE matches.video_id = video_files.video_id), folder, name, created_at
FROM video_files;

-- The replays that no video uses were only saved for later. The cleaner deletes the files of those that have any.
DELETE FROM matches
WHERE status = 'pending' AND NOT EXISTS (SELECT 1 FROM match_files WHERE match_files.match_id = matches.id);
UPDATE matches SET status = 'failed', error = 'No video used it' WHERE status = 'pending';

ALTER TABLE matches ALTER COLUMN status SET DEFAULT 'ready';
ALTER TABLE matches ADD CONSTRAINT matches_status_check
    CHECK (status IN ('ready', 'downloaded', 'rendered', 'edited', 'uploaded', 'cleaned', 'failed', 'waiting_for_user'));
ALTER TABLE matches ADD CONSTRAINT matches_waiting_for_user_check
    CHECK ((status = 'waiting_for_user') = (resume_status IS NOT NULL));

DROP INDEX matches_rocket_league_id_idx;
DROP INDEX matches_video_id_idx;
ALTER TABLE matches DROP COLUMN rocket_league_id;
ALTER TABLE matches DROP COLUMN playlist;
ALTER TABLE matches DROP COLUMN season;
ALTER TABLE matches DROP COLUMN played_at;
ALTER TABLE matches DROP COLUMN duration_seconds;
ALTER TABLE matches DROP COLUMN video_id;

DROP TABLE video_files;
DROP TABLE videos;
