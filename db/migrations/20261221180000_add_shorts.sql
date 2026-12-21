-- migrate:up
-- What the renderer got of each match's goals, for the shorts. render_token is the token of the render attempt, which
-- marks the render's generation: a match rendered again gets a new one, so the goal times of an earlier recording never
-- apply to the new one. events_version is the version of its events file. goal_capture_problem is set when the goals
-- can't be trusted, and then the match has no goals saved: zero goals is never a capture problem. All three are null
-- for a match rendered before the renderer captured goals: it is unavailable for shorts, not failed.
ALTER TABLE matches ADD COLUMN render_token TEXT
    CONSTRAINT matches_render_token_check CHECK (render_token ~ '^[0-9a-f]{32}$');
ALTER TABLE matches ADD COLUMN events_version INTEGER
    CONSTRAINT matches_events_version_check CHECK (events_version >= 1);
ALTER TABLE matches ADD COLUMN goal_capture_problem TEXT
    CONSTRAINT matches_goal_capture_problem_check CHECK (btrim(goal_capture_problem) <> '');
ALTER TABLE matches ADD CONSTRAINT matches_goal_capture_check
    CHECK ((render_token IS NULL) = (events_version IS NULL)
           AND (goal_capture_problem IS NULL OR render_token IS NOT NULL));

-- One row per goal of each render whose capture is complete, in the order they were scored. The scorer is the name and
-- team the replay lists, how they were found among its players, and the player when found (a replay player:
-- {key, name, team, platform, uid, epic_id}). seconds_to_end is when the goal shows in that render, counted back from
-- its end, set only when time_status is ok, and time_reason says why it isn't. The rows of earlier generations stay:
-- a finished short may use them. The cleaner never deletes them.
CREATE TABLE replay_events (
    id                 BIGINT           GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    match_id           BIGINT           NOT NULL REFERENCES matches (id) ON DELETE CASCADE,
    render_token       TEXT             NOT NULL
        CONSTRAINT replay_events_render_token_check CHECK (render_token ~ '^[0-9a-f]{32}$'),
    event_type         TEXT             NOT NULL
        CONSTRAINT replay_events_event_type_check CHECK (event_type IN ('goal')),
    event_order        INTEGER          NOT NULL
        CONSTRAINT replay_events_event_order_check CHECK (event_order >= 1),
    frame              INTEGER          NOT NULL
        CONSTRAINT replay_events_frame_check CHECK (frame >= 0),
    scorer_name        TEXT             NOT NULL,
    scorer_team        TEXT             NOT NULL
        CONSTRAINT replay_events_scorer_team_check CHECK (scorer_team IN ('blue', 'orange')),
    scorer_match       TEXT             NOT NULL
        CONSTRAINT replay_events_scorer_match_check
        CHECK (scorer_match IN ('resolved', 'ambiguous', 'not_found', 'uncertain_team')),
    scorer             JSONB
        CONSTRAINT replay_events_scorer_type_check CHECK (jsonb_typeof(scorer) = 'object'),
    by_recorded_player BOOLEAN          NOT NULL,
    time_status        TEXT             NOT NULL
        CONSTRAINT replay_events_time_status_check CHECK (time_status IN ('ok', 'outside_span', 'unavailable')),
    seconds_to_end     DOUBLE PRECISION
        CONSTRAINT replay_events_seconds_to_end_check CHECK (seconds_to_end <= 0 AND seconds_to_end > '-Infinity'),
    time_reason        TEXT,
    created_at         TIMESTAMPTZ      NOT NULL DEFAULT now(),
    CONSTRAINT replay_events_scorer_check CHECK ((scorer_match = 'resolved') = (scorer IS NOT NULL)),
    CONSTRAINT replay_events_by_recorded_player_check CHECK (NOT by_recorded_player OR scorer_match = 'resolved'),
    CONSTRAINT replay_events_time_check
        CHECK ((time_status = 'ok') = (seconds_to_end IS NOT NULL) AND (time_status = 'ok') = (time_reason IS NULL)),
    CONSTRAINT replay_events_generation_key UNIQUE (match_id, render_token, event_type, event_order),
    CONSTRAINT replay_events_id_match_id_key UNIQUE (id, match_id)
);

-- One short per video, made of plays of its matches. The pick is saved once, even when it gives no short (skipped, with
-- skip_reason), so a retry never chooses another one: short_key, the folder its files go in, and settings, the
-- [shorts] settings it was picked with, never change. The paths are relative to folders.shorts. The measured width,
-- height, fps, duration_seconds and size_bytes are those of the rendered file, and metadata is its text for each
-- platform, with the version of its format.
CREATE TABLE shorts (
    id               BIGINT           GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    video_id         BIGINT           NOT NULL CONSTRAINT shorts_video_id_key UNIQUE REFERENCES videos (id),
    short_key        TEXT             NOT NULL CONSTRAINT shorts_short_key_key UNIQUE
        CONSTRAINT shorts_short_key_check CHECK (short_key ~ '^v[0-9]+-[0-9a-f]{8}$'),
    layout           TEXT
        CONSTRAINT shorts_layout_check CHECK (layout IN ('blurred_background')),
    settings         JSONB            NOT NULL
        CONSTRAINT shorts_settings_check CHECK (jsonb_typeof(settings) = 'object'),
    state            TEXT             NOT NULL DEFAULT 'pending_render'
        CONSTRAINT shorts_state_check CHECK (state IN ('pending_render', 'rendered', 'ready', 'failed', 'skipped')),
    skip_reason      TEXT
        CONSTRAINT shorts_skip_reason_check
        CHECK (skip_reason IN ('no_eligible_goals', 'under_min_length', 'no_trustworthy_goals')),
    error            TEXT,
    failed_stage     TEXT
        CONSTRAINT shorts_failed_stage_check CHECK (failed_stage IN ('render', 'metadata')),
    attempts         INTEGER          NOT NULL DEFAULT 0
        CONSTRAINT shorts_attempts_check CHECK (attempts >= 0),
    video_path       TEXT
        CONSTRAINT shorts_video_path_check
        CHECK (video_path ~ '^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$'),
    package_path     TEXT
        CONSTRAINT shorts_package_path_check
        CHECK (package_path ~ '^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$'),
    width            INTEGER          CONSTRAINT shorts_width_check CHECK (width > 0),
    height           INTEGER          CONSTRAINT shorts_height_check CHECK (height > 0),
    fps              DOUBLE PRECISION CONSTRAINT shorts_fps_check CHECK (fps > 0 AND fps <= 60),
    duration_seconds DOUBLE PRECISION
        CONSTRAINT shorts_duration_seconds_check CHECK (duration_seconds > 0 AND duration_seconds <= 60),
    size_bytes       BIGINT           CONSTRAINT shorts_size_bytes_check CHECK (size_bytes > 0),
    metadata         JSONB
        CONSTRAINT shorts_metadata_type_check CHECK (jsonb_typeof(metadata) = 'object'),
    metadata_version INTEGER
        CONSTRAINT shorts_metadata_version_check CHECK (metadata_version >= 1),
    created_at       TIMESTAMPTZ      NOT NULL DEFAULT now(),
    CONSTRAINT shorts_skipped_check
        CHECK ((state = 'skipped') = (skip_reason IS NOT NULL) AND (state = 'skipped') = (layout IS NULL)),
    CONSTRAINT shorts_failed_check
        CHECK ((state = 'failed') = (failed_stage IS NOT NULL) AND (state <> 'failed' OR error IS NOT NULL)),
    CONSTRAINT shorts_rendered_check
        CHECK (state NOT IN ('rendered', 'ready')
               OR (video_path IS NOT NULL AND width IS NOT NULL AND height IS NOT NULL AND fps IS NOT NULL
                   AND duration_seconds IS NOT NULL AND size_bytes IS NOT NULL)),
    CONSTRAINT shorts_ready_check CHECK (state <> 'ready' OR (package_path IS NOT NULL AND metadata IS NOT NULL)),
    CONSTRAINT shorts_metadata_check CHECK ((metadata IS NULL) = (metadata_version IS NULL))
);

CREATE INDEX shorts_state_idx ON shorts (state);

-- The plays of each short, in the order they play. Each one is a goal of one of the video's matches, cut from that
-- match's render: its start, its goal and its end are counted in seconds from the start of the render. The goal is
-- always inside the play.
CREATE TABLE short_plays (
    short_id      BIGINT           NOT NULL REFERENCES shorts (id) ON DELETE CASCADE,
    play_order    INTEGER          NOT NULL
        CONSTRAINT short_plays_play_order_check CHECK (play_order >= 1),
    match_id      BIGINT           NOT NULL,
    event_id      BIGINT           NOT NULL,
    start_seconds DOUBLE PRECISION NOT NULL,
    goal_seconds  DOUBLE PRECISION NOT NULL,
    end_seconds   DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (short_id, play_order),
    CONSTRAINT short_plays_event_key UNIQUE (short_id, event_id),
    -- A play's match is always its goal's match.
    CONSTRAINT short_plays_event_fkey FOREIGN KEY (event_id, match_id) REFERENCES replay_events (id, match_id),
    CONSTRAINT short_plays_window_check
        CHECK (0 <= start_seconds AND start_seconds < goal_seconds AND goal_seconds < end_seconds
               AND end_seconds < 'Infinity')
);

CREATE INDEX short_plays_event_idx ON short_plays (event_id, match_id);

-- migrate:down
DROP TABLE short_plays;
DROP TABLE shorts;
DROP TABLE replay_events;

ALTER TABLE matches DROP CONSTRAINT matches_goal_capture_check;
ALTER TABLE matches DROP COLUMN goal_capture_problem;
ALTER TABLE matches DROP COLUMN events_version;
ALTER TABLE matches DROP COLUMN render_token;
