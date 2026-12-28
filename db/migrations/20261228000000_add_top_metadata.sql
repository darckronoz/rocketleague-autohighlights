-- migrate:up
-- What the top goes to YouTube with. The title and description checks are YouTube's limits, as for the videos.
-- thumbnail is its file name in folders.thumbnails. The three are saved together once the top has its video, and an
-- edit made later clears them, as it moves the goals the description gives the times of.
ALTER TABLE tops ADD COLUMN title TEXT
    CONSTRAINT tops_title_check CHECK (btrim(title) <> '' AND char_length(title) <= 100 AND title !~ '[<>]');
ALTER TABLE tops ADD COLUMN description TEXT
    CONSTRAINT tops_description_check CHECK (octet_length(description) <= 5000 AND description !~ '[<>]');
ALTER TABLE tops ADD COLUMN thumbnail TEXT
    CONSTRAINT tops_thumbnail_check CHECK (thumbnail !~ '[/\\]' AND thumbnail NOT IN ('', '.', '..'));
ALTER TABLE tops ADD CONSTRAINT tops_metadata_check
    CHECK (num_nonnulls(title, description, thumbnail) = 0
           OR (num_nonnulls(title, description, thumbnail) = 3 AND video IS NOT NULL));

-- migrate:down
ALTER TABLE tops DROP CONSTRAINT tops_metadata_check;
ALTER TABLE tops DROP COLUMN thumbnail;
ALTER TABLE tops DROP COLUMN description;
ALTER TABLE tops DROP COLUMN title;
