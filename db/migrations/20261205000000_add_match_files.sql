-- migrate:up
-- The files the jobs saved for each match, which the cleaner deletes once the match is uploaded. folder is the data
-- folder the file is in, and each job finds that folder on its own machine. name is the file's name in that folder.
CREATE TABLE match_files (
    match_id   BIGINT      NOT NULL REFERENCES matches (id) ON DELETE CASCADE,
    folder     TEXT        NOT NULL
        CONSTRAINT match_files_folder_check CHECK (folder IN ('replays', 'renders', 'edits', 'thumbnails')),
    name       TEXT        NOT NULL
        CONSTRAINT match_files_name_check CHECK (name !~ '[/\\]' AND name NOT IN ('', '.', '..')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, folder, name)
);

-- The files of the matches tracked so far, from how far each one got. Failed matches are skipped: the stage they failed
-- at is not stored.
INSERT INTO match_files (match_id, folder, name)
SELECT id, 'replays', ballchasing_id::text || '.replay'
FROM matches
WHERE status IN ('downloaded', 'rendered', 'edited', 'uploaded');

INSERT INTO match_files (match_id, folder, name)
SELECT id, 'renders', ballchasing_id::text || suffix
FROM matches, unnest(ARRAY['.mp4', '.boost.csv', '.pov.csv']) AS suffix
WHERE status IN ('rendered', 'edited', 'uploaded');

INSERT INTO match_files (match_id, folder, name)
SELECT id, 'edits', ballchasing_id::text || '.mp4'
FROM matches
WHERE status IN ('edited', 'uploaded');

INSERT INTO match_files (match_id, folder, name)
SELECT id, 'thumbnails', ballchasing_id::text || '.png'
FROM matches
WHERE status IN ('edited', 'uploaded') AND video_title IS NOT NULL;

-- migrate:down
DROP TABLE match_files;
