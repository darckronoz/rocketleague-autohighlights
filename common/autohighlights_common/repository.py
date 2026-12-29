"""Access to the `matches` and `videos` tables, which track each replay and each video through the pipeline jobs."""

from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

from autohighlights_common.database import Database
from autohighlights_common.highlights import GoalCapture, ShortState, save_capture
from autohighlights_common.matches import (
    PRIVATE_PLAYLIST,
    PRIVATE_TEAM_SIZE,
    Eligibility,
    Match,
    MatchFile,
    MatchFolder,
    MatchPlayer,
    MatchProgress,
    MatchStats,
    MatchStatus,
    Player,
    ProPlayer,
    Replay,
    SavedReplay,
)
from autohighlights_common.videos import (
    IncompleteVideo,
    PendingUpload,
    ProcessingUpload,
    Video,
    VideoProgress,
    VideoQueue,
    VideoStatus,
    WaitingVideo,
    best_first,
)

# The columns `_to_match` reads, with the match's video joined.
MATCH_COLUMNS = ("matches.id, matches.video_id, matches.ballchasing_id, matches.download_url, matches.pro_players, "
                 "matches.replay_players, matches.replay_stats, matches.playlist, matches.played_at, videos.player")
# The columns `_to_saved_replay` reads.
SAVED_REPLAY_COLUMNS = "id, ballchasing_id, pro_players, played_at, duration_seconds, playlist, player_accounts"
# The matches waiting in a status for the downloader or the renderer. A video that lost a match, or waits for the user,
# has none waiting.
MATCHES_WAITING = f"""
    FROM matches JOIN videos ON videos.id = matches.video_id
    WHERE matches.status = %s AND videos.status = '{VideoStatus.ASSEMBLING}'
"""
# The match a job takes next: one of the oldest video's, so each video gets done before the next one starts.
NEXT_MATCH_QUERY = f"SELECT {MATCH_COLUMNS} {MATCHES_WAITING} ORDER BY videos.id, matches.id LIMIT 1"
# The videos the editor takes: every match is rendered.
EVERY_MATCH_RENDERED = f"""
    videos.status = '{VideoStatus.ASSEMBLING}' AND NOT EXISTS (
        SELECT 1 FROM matches WHERE matches.video_id = videos.id AND matches.status <> '{MatchStatus.RENDERED}')
"""
# The videos in each queue.
VIDEOS_WAITING = {
    VideoQueue.EDIT: EVERY_MATCH_RENDERED,
    VideoQueue.SHORT: f"""
        {EVERY_MATCH_RENDERED} AND EXISTS (
            SELECT 1 FROM matches LEFT JOIN shorts ON shorts.match_id = matches.id
            WHERE matches.video_id = videos.id AND (shorts.id IS NULL OR shorts.state = '{ShortState.PENDING_RENDER}'))
    """,
    VideoQueue.METADATA: f"videos.status = '{VideoStatus.EDITED}' AND videos.title IS NULL",
    VideoQueue.UPLOAD: f"""
        videos.status = '{VideoStatus.EDITED}' AND videos.title IS NOT NULL AND videos.description IS NOT NULL
        AND NOT videos.thumbnail_set
    """,
    VideoQueue.CLEAN: f"videos.status = '{VideoStatus.UPLOADED}'",
    VideoQueue.CLEAN_FAILED: f"""
        videos.status = '{VideoStatus.FAILED}' AND (
            EXISTS (SELECT 1 FROM video_files WHERE video_files.video_id = videos.id)
            OR EXISTS (SELECT 1 FROM match_files JOIN matches ON matches.id = match_files.match_id
                       WHERE matches.video_id = videos.id))
    """,
}
# Those whose upload already started come first, then the oldest.
VIDEO_ORDER = "videos.youtube_video_id IS NULL, videos.upload_session_uri IS NULL, videos.id"
# The videos waiting for a job, the closest to YouTube first, in the order the jobs take them.
IN_PROGRESS_QUERY = f"""
    SELECT videos.id
    FROM videos
    WHERE videos.status = '{VideoStatus.ASSEMBLING}'
       OR (videos.status = '{VideoStatus.EDITED}' AND NOT videos.thumbnail_set)
    ORDER BY CASE
        WHEN {VIDEOS_WAITING[VideoQueue.UPLOAD]} THEN 0
        WHEN {VIDEOS_WAITING[VideoQueue.METADATA]} THEN 1
        WHEN {VIDEOS_WAITING[VideoQueue.EDIT]} THEN 2
        WHEN NOT EXISTS (SELECT 1 FROM matches
                         WHERE matches.video_id = videos.id AND matches.status = '{MatchStatus.READY}') THEN 3
        ELSE 4
    END, {VIDEO_ORDER}
"""
# The oldest match no video uses, failed or let go by its video, whose files are still recorded, for the cleaner.
NEXT_UNUSED_WITH_FILES_QUERY = """
    SELECT id, ballchasing_id, status, render_attempts, error
    FROM matches
    WHERE video_id IS NULL AND EXISTS (SELECT 1 FROM match_files WHERE match_files.match_id = matches.id)
    ORDER BY id
    LIMIT 1
"""
# The replays no video uses that a new video may use, with the parameters `_eligible` gives: played since a date, in
# one of the playlists, long enough, and with one of the listed players. A private one needs all its players'
# accounts, 2 on each team. Of the replays of one game, only the first one saved counts, and none once a video uses
# one of them. Two replays are of one game when they share its rocket_league_id, or when they have the same players and
# were played closer together than the shorter one lasts, as the same players can't be in two games at once: a
# tournament's referee can upload one game twice, with two IDs.
ELIGIBLE_REPLAYS = f"""
    FROM matches
    WHERE status = '{MatchStatus.PENDING}' AND duration_seconds >= %(min_seconds)s AND played_at >= %(since)s
      AND playlist = ANY(%(playlists)s)
      AND (playlist <> '{PRIVATE_PLAYLIST}' OR cardinality(player_accounts) = {2 * PRIVATE_TEAM_SIZE})
      AND EXISTS (
          SELECT 1 FROM jsonb_array_elements(pro_players) AS pro
          WHERE concat(pro ->> 'platform', ':', pro ->> 'platform_id') = ANY(%(accounts)s))
      AND NOT EXISTS (
          SELECT 1 FROM matches AS same_game
          WHERE (same_game.rocket_league_id = matches.rocket_league_id
                 OR (same_game.player_accounts = matches.player_accounts
                     AND abs(extract(epoch FROM same_game.played_at - matches.played_at))
                         < least(same_game.duration_seconds, matches.duration_seconds)))
            AND same_game.id <> matches.id
            AND (same_game.video_id IS NOT NULL
                 OR (same_game.status = '{MatchStatus.PENDING}' AND same_game.id < matches.id)))
"""
# Whether a connection holds the advisory lock that pg_try_advisory_lock(hashtext(name)) takes. pg_locks shows a lock
# on a bigint key as its high half in classid and its low half in objid, both unsigned, with objsubid 1.
LOCK_HELD_QUERY = """
    WITH lock AS (SELECT hashtext(%s)::bigint AS key)
    SELECT EXISTS (
        SELECT 1
        FROM pg_locks, lock
        WHERE pg_locks.locktype = 'advisory'
          AND pg_locks.granted
          AND pg_locks.objsubid = 1
          AND pg_locks.database = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND pg_locks.classid = ((lock.key >> 32) & 4294967295)::oid
          AND pg_locks.objid = (lock.key & 4294967295)::oid
    )
"""


class MatchRepository(Database):
    """The matches and their videos."""

    # --- The scraper: the replays it saves, and the videos it makes of them ---

    def save_replay(self, replay: Replay) -> bool:
        """Save the replay as a pending match. Returns False if it is already tracked: then it only gets the details
        the scraper did not store when it was scraped, if it lacks them, and keeps its players as they are."""
        details = (replay.duration_seconds, replay.played_at, replay.season, replay.playlist, replay.rocket_league_id)
        accounts = None if replay.player_accounts is None else list(replay.player_accounts)
        row = self._connection.execute(
            """
            INSERT INTO matches (ballchasing_id, download_url, pro_players, status, duration_seconds, played_at, season,
                                 playlist, rocket_league_id, player_accounts)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ballchasing_id) DO NOTHING
            RETURNING id
            """,
            (replay.ballchasing_id, replay.download_url, Jsonb([player.to_dict() for player in replay.pro_players]),
             MatchStatus.PENDING.value, *details, accounts),
        ).fetchone()
        if row is None:
            self._connection.execute(
                """
                UPDATE matches SET duration_seconds = %s, played_at = %s, season = %s, playlist = %s,
                                   rocket_league_id = %s
                WHERE ballchasing_id = %s AND duration_seconds IS NULL
                """,
                (*details, replay.ballchasing_id),
            )
        return row is not None

    def unused_replays(self, eligibility: Eligibility) -> list[SavedReplay]:
        """The saved replays that no video uses and a new video may use, newest first, with each game only once."""
        rows = self._connection.execute(f"SELECT {SAVED_REPLAY_COLUMNS} {ELIGIBLE_REPLAYS} ORDER BY played_at DESC, id",
                                        _eligible(eligibility)).fetchall()
        return [_to_saved_replay(row) for row in rows]

    def count_unused_replays(self, eligibility: Eligibility) -> int:
        """How many of `unused_replays` wait for a video."""
        return self._connection.execute(f"SELECT count(*) {ELIGIBLE_REPLAYS}", _eligible(eligibility)).fetchone()[0]

    def last_videos(self) -> dict[tuple[str | None, str | None], datetime]:
        """When each player last got a video, by their account: when the scraper made the newest of theirs that didn't
        fail."""
        rows = self._connection.execute(
            """
            SELECT player ->> 'platform', player ->> 'platform_id', max(created_at)
            FROM videos
            WHERE status <> %s
            GROUP BY 1, 2
            """,
            (VideoStatus.FAILED.value,),
        ).fetchall()
        return {(platform, platform_id): last for platform, platform_id, last in rows}

    def create_video(self, player: Player, match_ids: Sequence[int]) -> int:
        """Make a video of the player's pending matches, which can then be downloaded. Returns its ID."""
        with self._connection.transaction():
            video_id = self._connection.execute(
                "INSERT INTO videos (player, status) VALUES (%s, %s) RETURNING id",
                (Jsonb(Player(player.name, player.platform, player.platform_id).to_dict()),
                 VideoStatus.ASSEMBLING.value),
            ).fetchone()[0]
            self._use_matches(video_id, match_ids)
        return video_id

    def incomplete_videos(self) -> list[IncompleteVideo]:
        """The videos that lost a match, oldest first, each with the matches it still has."""
        videos = self._connection.execute(
            "SELECT id, player FROM videos WHERE status = %s ORDER BY id", (VideoStatus.INCOMPLETE.value,),
        ).fetchall()
        return [
            IncompleteVideo(video_id, Player.from_dict(player), tuple(
                _to_saved_replay(row) for row in self._connection.execute(
                    f"SELECT {SAVED_REPLAY_COLUMNS} FROM matches WHERE video_id = %s ORDER BY id", (video_id,),
                ).fetchall()
            ))
            for video_id, player in videos
        ]

    def count_incomplete_videos(self) -> int:
        return self.count_videos_by_status()[VideoStatus.INCOMPLETE]

    def repair_video(self, video_id: int, match_ids: Sequence[int]) -> None:
        """Let an incomplete video go on, with these pending matches added to those it still has."""
        with self._connection.transaction():
            self._use_matches(video_id, match_ids)
            self._update_video(video_id, "status = %s, error = NULL", VideoStatus.ASSEMBLING.value)

    def release_video(self, video_id: int) -> None:
        """Give up on an incomplete video: the matches it still has are pending again, for another video, and the
        cleaner deletes their files."""
        with self._connection.transaction():
            self._connection.execute(
                "UPDATE matches SET status = %s, video_id = NULL, render_attempts = 0 WHERE video_id = %s",
                (MatchStatus.PENDING.value, video_id),
            )
            self._connection.execute("DELETE FROM videos WHERE id = %s", (video_id,))

    # --- The downloader and the renderer, which take one match at a time ---

    @contextmanager
    def claim_next(self, status: MatchStatus) -> Iterator[Match | None]:
        """Lock the next match of a video in `status` for the duration of the block, or yield None if there is none.

        Matches locked by another job are skipped. Changes made in the block are committed when it
        exits normally and rolled back if it raises, which leaves the match in `status` for a later run.
        """
        with self._connection.transaction():
            row = self._connection.execute(f"{NEXT_MATCH_QUERY} FOR UPDATE OF matches SKIP LOCKED",
                                           (status.value,)).fetchone()
            yield _to_match(row) if row else None

    def next_match(self, status: MatchStatus) -> Match | None:
        """The match `claim_next` would take, without locking it."""
        row = self._connection.execute(NEXT_MATCH_QUERY, (status.value,)).fetchone()
        return _to_match(row) if row else None

    def count_matches(self, status: MatchStatus, videos: Collection[int] | None = None) -> int:
        """How many matches `claim_next` could take, locked or not: all of them, or those of `videos`."""
        return self._connection.execute(
            f"SELECT count(*) {MATCHES_WAITING} AND (%s::bigint[] IS NULL OR videos.id = ANY(%s))",
            (status.value, *_ids(videos)),
        ).fetchone()[0]

    def match_progress(self, match_id: int) -> MatchProgress:
        row = self._connection.execute(
            "SELECT ballchasing_id, status, render_attempts, error FROM matches WHERE id = %s", (match_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Match {match_id} does not exist.")
        return _to_match_progress(row)

    def count_failed_matches(self) -> int:
        return self._connection.execute("SELECT count(*) FROM matches WHERE status = %s",
                                        (MatchStatus.FAILED.value,)).fetchone()[0]

    def mark_downloaded(self, match_id: int, stats: MatchStats) -> None:
        self._update_match(match_id, "status = %s, replay_stats = %s", MatchStatus.DOWNLOADED.value,
                           Jsonb(stats.to_dict()))

    def mark_rendered(self, match_id: int, players: Sequence[MatchPlayer], capture: GoalCapture) -> str | None:
        """Mark the match rendered, with its players and what the renderer got of its goals (see `save_capture`).
        Returns the goal capture's problem as saved, or None if its goals are saved: a problem never stops the match."""
        with self._connection.transaction():
            self._update_match(match_id, "status = %s, replay_players = %s", MatchStatus.RENDERED.value,
                               Jsonb([entry.to_dict() for entry in players]))
            return save_capture(self._connection, match_id, capture)

    def add_render_attempt(self, match_id: int) -> int:
        """Count a failed render attempt and return how many there have been."""
        self._update_match(match_id, "render_attempts = render_attempts + 1")
        return self.match_progress(match_id).render_attempts

    def mark_match_failed(self, match: Match, error: str) -> None:
        """Mark the match failed and take it out of its video, which is incomplete until the scraper repairs it."""
        with self._connection.transaction():
            self._update_match(match.id, "status = %s, error = %s, video_id = NULL", MatchStatus.FAILED.value, error)
            self._update_video(match.video_id, "status = %s, error = %s", VideoStatus.INCOMPLETE.value,
                               f"It lost match {match.ballchasing_id}: {error}")

    # --- The editor and the metadata job, which take one video at a time, and the cleaner ---

    @contextmanager
    def claim_next_video(self, queue: VideoQueue) -> Iterator[Video | None]:
        """Lock the next video in `queue` for the duration of the block, or yield None if there is none, as
        `claim_next` does with a match.

        The lock still keeps every other job off the video, but lets another connection add rows that refer to it. Its
        matches aren't locked, so the editor saves their shorts on a connection of its own, committed apart from the
        block."""
        with self._connection.transaction():
            row = self._connection.execute(
                f"""
                SELECT videos.id, videos.player FROM videos WHERE {VIDEOS_WAITING[queue]} ORDER BY {VIDEO_ORDER} LIMIT 1
                FOR NO KEY UPDATE OF videos SKIP LOCKED
                """,
            ).fetchone()
            yield Video(row[0], Player.from_dict(row[1]), self._matches_of(row[0])) if row else None

    def next_video(self, queue: VideoQueue) -> int | None:
        """The ID of the video `claim_next_video` would take, without locking it."""
        row = self._connection.execute(
            f"SELECT videos.id FROM videos WHERE {VIDEOS_WAITING[queue]} ORDER BY {VIDEO_ORDER} LIMIT 1",
        ).fetchone()
        return row[0] if row else None

    def count_videos(self, queue: VideoQueue, videos: Collection[int] | None = None) -> int:
        """How many videos are in `queue`: all of them, or those of `videos`."""
        return self._connection.execute(
            f"SELECT count(*) FROM videos WHERE ({VIDEOS_WAITING[queue]}) "
            "AND (%s::bigint[] IS NULL OR videos.id = ANY(%s))",
            _ids(videos),
        ).fetchone()[0]

    def videos_in_progress(self) -> list[int]:
        """The IDs of the videos waiting for a job, the closest to YouTube first. A video that is incomplete, failed or
        waiting for the user waits for none, and neither does one YouTube has with its thumbnail."""
        return [video_id for (video_id,) in self._connection.execute(IN_PROGRESS_QUERY).fetchall()]

    def video_progress(self, video_id: int) -> VideoProgress:
        row = self._connection.execute(
            "SELECT id, player, status, title IS NOT NULL, thumbnail_set, error, warning FROM videos WHERE id = %s",
            (video_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Video {video_id} does not exist.")
        video_id, player, status, *rest = row
        return VideoProgress(video_id, Player.from_dict(player), VideoStatus(status), *rest)

    def count_videos_by_status(self) -> dict[VideoStatus, int]:
        """How many videos are in each status, 0 for a status no video is in."""
        rows = self._connection.execute("SELECT status, count(*) FROM videos GROUP BY status").fetchall()
        return {status: 0 for status in VideoStatus} | {VideoStatus(status): count for status, count in rows}

    def update_video_status(self, video_id: int, status: VideoStatus) -> None:
        self._update_video(video_id, "status = %s", status.value)

    def mark_video_failed(self, video_id: int, error: str) -> None:
        """Mark the video failed, and free its publish slot. Its matches stay in it: no other video uses them."""
        self._update_video(video_id, "status = %s, error = %s, publish_at = NULL, upload_session_uri = NULL",
                           VideoStatus.FAILED.value, error)

    def video_titles(self, player: Player) -> set[str]:
        """The titles given so far to the videos of `player`, found by their account."""
        rows = self._connection.execute(
            """
            SELECT title FROM videos
            WHERE title IS NOT NULL AND player ->> 'platform' = %s AND player ->> 'platform_id' = %s
            """,
            player.account,
        ).fetchall()
        return {title for (title,) in rows}

    def set_metadata(self, video_id: int, title: str, description: str, warning: str | None = None) -> None:
        """Give the video its YouTube title and description, which lets the uploader take it. `warning` is a problem
        that didn't stop the video, such as the LLM writing nothing usable."""
        self._update_video(video_id, "title = %s, description = %s, warning = %s", title, description, warning)

    # --- The files the jobs save, for the cleaner to delete ---

    def add_match_files(self, match_id: int, folder: MatchFolder, names: Sequence[str]) -> None:
        """Record files saved for the match in `folder`. Files already recorded are kept."""
        self._add_files("match", match_id, folder, names)

    def add_video_files(self, video_id: int, folder: MatchFolder, names: Sequence[str]) -> None:
        """Record files saved for the video in `folder`. Files already recorded are kept."""
        self._add_files("video", video_id, folder, names)

    def match_files(self, match_id: int) -> list[MatchFile]:
        return self._files("SELECT folder, name FROM match_files WHERE match_id = %s ORDER BY folder, name", match_id)

    def video_files(self, video_id: int) -> list[MatchFile]:
        """The video's own files, without those of its matches."""
        return self._files("SELECT folder, name FROM video_files WHERE video_id = %s ORDER BY folder, name", video_id)

    def forget_match_files(self, match_id: int) -> None:
        """Delete the match's rows in `match_files`, once its files are gone."""
        self._connection.execute("DELETE FROM match_files WHERE match_id = %s", (match_id,))

    def forget_video_files(self, video_id: int) -> None:
        """Delete the rows of the video's files and of its matches' files, once they are gone."""
        with self._connection.transaction():
            self._connection.execute("DELETE FROM video_files WHERE video_id = %s", (video_id,))
            self._connection.execute(
                "DELETE FROM match_files USING matches WHERE matches.id = match_files.match_id AND matches.video_id = %s",
                (video_id,),
            )

    @contextmanager
    def claim_next_unused_with_files(self) -> Iterator[tuple[int, MatchProgress] | None]:
        """Lock the oldest match that no video uses, failed or let go by its video, and that still has files recorded,
        as `claim_next` does. Yields its ID and how far it got."""
        with self._connection.transaction():
            row = self._connection.execute(f"{NEXT_UNUSED_WITH_FILES_QUERY} FOR UPDATE OF matches SKIP LOCKED",
                                           ).fetchone()
            yield (row[0], _to_match_progress(row[1:])) if row else None

    # --- The uploader ---

    def next_upload(self) -> PendingUpload | None:
        """The next video to upload, or to give its thumbnail."""
        row = self._connection.execute(
            f"""
            SELECT id, player, title, description, publish_at, upload_session_uri, youtube_video_id
            FROM videos
            WHERE {VIDEOS_WAITING[VideoQueue.UPLOAD]}
            ORDER BY {VIDEO_ORDER}
            LIMIT 1
            """,
        ).fetchone()
        return PendingUpload(row[0], Player.from_dict(row[1]), *row[2:]) if row else None

    def taken_slots(self, since: datetime) -> set[datetime]:
        """The publish times reserved at or after `since`, for the videos and for the tops, which share their slots."""
        return taken_slots(self._connection, since)

    def start_upload(self, video_id: int, publish_at: datetime, session_uri: str) -> None:
        self._update_video(video_id, "publish_at = %s, upload_session_uri = %s", publish_at, session_uri)

    def reset_upload(self, video_id: int) -> None:
        """Forget an upload session that YouTube never finished, and free its slot."""
        self._update_video(video_id, "publish_at = NULL, upload_session_uri = NULL")

    def set_youtube_video(self, video_id: int, youtube_id: str) -> None:
        self._update_video(video_id, "youtube_video_id = %s, upload_session_uri = NULL, uploaded_at = now()",
                           youtube_id)

    def recent_uploads(self, since: datetime) -> list[datetime]:
        """When YouTube got each video, short and top uploaded after `since`, earliest first."""
        rows = self._connection.execute(
            """
            SELECT uploaded_at FROM videos WHERE uploaded_at > %(since)s
            UNION ALL
            SELECT uploaded_at FROM shorts WHERE uploaded_at > %(since)s
            UNION ALL
            SELECT uploaded_at FROM tops WHERE uploaded_at > %(since)s
            ORDER BY uploaded_at
            """,
            {"since": since},
        ).fetchall()
        return [uploaded_at for (uploaded_at,) in rows]

    def mark_thumbnail_set(self, video_id: int) -> None:
        """Record that YouTube has the video and its thumbnail, so it only waits for YouTube's processing."""
        self._update_video(video_id, "thumbnail_set = true")

    def skip_thumbnail(self, video_id: int, warning: str) -> None:
        """Record that the video goes out without its thumbnail, which YouTube refused, and why. It then only waits for
        YouTube's processing, as if the thumbnail were set."""
        self._update_video(video_id, "thumbnail_set = true, warning = %s", warning)

    def processing_uploads(self) -> list[ProcessingUpload]:
        """The edited videos that YouTube has with their thumbnail, oldest first."""
        rows = self._connection.execute(
            """
            SELECT id, player, youtube_video_id
            FROM videos
            WHERE status = %s AND youtube_video_id IS NOT NULL AND thumbnail_set
            ORDER BY id
            """,
            (VideoStatus.EDITED.value,),
        ).fetchall()
        return [ProcessingUpload(video_id, Player.from_dict(player), youtube_id)
                for video_id, player, youtube_id in rows]

    def mark_uploaded(self, video_id: int) -> None:
        """Record that YouTube processed the video, so its files aren't needed any more."""
        self.update_video_status(video_id, VideoStatus.UPLOADED)

    def mark_upload_failed(self, video_id: int, error: str) -> None:
        """Record that the video can't be uploaded, or that YouTube couldn't process it, and why."""
        self.mark_video_failed(video_id, error)

    # --- The orchestrator ---

    def wait_for_user(self, video_id: int, reason: str) -> None:
        """Set aside an assembling video until the user says it can go on."""
        self._update_video(video_id, "status = %s, error = %s", VideoStatus.WAITING_FOR_USER.value, reason)

    def waiting_for_user(self) -> list[WaitingVideo]:
        """The videos waiting for the user, oldest first."""
        rows = self._connection.execute("SELECT id, player, error FROM videos WHERE status = %s ORDER BY id",
                                        (VideoStatus.WAITING_FOR_USER.value,)).fetchall()
        return [WaitingVideo(video_id, Player.from_dict(player), reason) for video_id, player, reason in rows]

    def resume_waiting(self) -> int:
        """Put every video waiting for the user back in line. Returns how many there were."""
        return self._connection.execute(
            "UPDATE videos SET status = %s, error = NULL WHERE status = %s",
            (VideoStatus.ASSEMBLING.value, VideoStatus.WAITING_FOR_USER.value),
        ).rowcount

    def try_lock(self, name: str) -> bool:
        """Take the lock called `name` until the connection closes. Returns False if another connection holds it."""
        return self._connection.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (name,)).fetchone()[0]

    def lock_held(self, name: str) -> bool:
        """Whether any connection holds the lock called `name`, as `try_lock` takes it, without taking it: taking it,
        even for an instant, could make a run that starts then believe another run holds it."""
        return self._connection.execute(LOCK_HELD_QUERY, (name,)).fetchone()[0]

    def _use_matches(self, video_id: int, match_ids: Sequence[int]) -> None:
        """Put pending matches in the video. Raises LookupError if any isn't pending."""
        used = self._connection.execute(
            "UPDATE matches SET status = %s, video_id = %s WHERE id = ANY(%s) AND status = %s",
            (MatchStatus.READY.value, video_id, list(match_ids), MatchStatus.PENDING.value),
        ).rowcount
        if used != len(match_ids):
            raise LookupError(f"Only {used} of the matches {list(match_ids)} are pending, for video {video_id}.")

    def _matches_of(self, video_id: int) -> tuple[Match, ...]:
        rows = self._connection.execute(
            f"""
            SELECT {MATCH_COLUMNS}
            FROM matches JOIN videos ON videos.id = matches.video_id
            WHERE videos.id = %s
            ORDER BY matches.id
            """,
            (video_id,),
        ).fetchall()
        return best_first(_to_match(row) for row in rows)

    def _add_files(self, owner: str, owner_id: int, folder: MatchFolder, names: Sequence[str]) -> None:
        self._connection.execute(
            f"""
            INSERT INTO {owner}_files ({owner}_id, folder, name)
            SELECT %s, %s, unnest(%s::text[])
            ON CONFLICT DO NOTHING
            """,
            (owner_id, folder.value, list(names)),
        )

    def _files(self, query: str, owner_id: int) -> list[MatchFile]:
        rows = self._connection.execute(query, (owner_id,)).fetchall()
        return [MatchFile(MatchFolder(folder), name) for folder, name in rows]

    def _update_match(self, match_id: int, changes: str, *params) -> None:
        if self._connection.execute(f"UPDATE matches SET {changes} WHERE id = %s", (*params, match_id)).rowcount != 1:
            raise LookupError(f"Match {match_id} does not exist.")

    def _update_video(self, video_id: int, changes: str, *params) -> None:
        if self._connection.execute(f"UPDATE videos SET {changes} WHERE id = %s", (*params, video_id)).rowcount != 1:
            raise LookupError(f"Video {video_id} does not exist.")


def taken_slots(connection: psycopg.Connection, since: datetime) -> set[datetime]:
    """The publish times that the videos and the tops reserved at or after `since`."""
    rows = connection.execute(
        """
        SELECT publish_at FROM videos WHERE publish_at >= %(since)s
        UNION ALL
        SELECT publish_at FROM tops WHERE publish_at >= %(since)s
        """,
        {"since": since},
    ).fetchall()
    return {publish_at for (publish_at,) in rows}


def _ids(videos: Collection[int] | None) -> tuple[list[int] | None, list[int] | None]:
    ids = None if videos is None else list(videos)
    return ids, ids


def _pros(stored: list[dict]) -> tuple[ProPlayer, ...]:
    return tuple(ProPlayer.from_dict(player) for player in stored)


def _to_match(row: tuple) -> Match:
    (match_id, video_id, ballchasing_id, download_url, pro_players, replay_players, replay_stats, playlist, played_at,
     player) = row
    account = Player.from_dict(player).account
    return Match(
        id=match_id,
        video_id=video_id,
        ballchasing_id=ballchasing_id,
        download_url=download_url,
        player=next((pro for pro in _pros(pro_players) if pro.account == account), None),
        players=tuple(MatchPlayer.from_dict(entry) for entry in replay_players or ()),
        stats=MatchStats.from_dict(replay_stats) if replay_stats else None,
        playlist=playlist,
        played_at=played_at,
    )


def _eligible(eligibility: Eligibility) -> dict:
    """The parameters of ELIGIBLE_REPLAYS."""
    return {"min_seconds": eligibility.min_seconds, "since": eligibility.since,
            "playlists": list(eligibility.playlists), "accounts": list(eligibility.accounts)}


def _to_saved_replay(row: tuple) -> SavedReplay:
    match_id, ballchasing_id, pro_players, played_at, duration_seconds, playlist, player_accounts = row
    return SavedReplay(match_id, ballchasing_id, _pros(pro_players), played_at, duration_seconds, playlist,
                       None if player_accounts is None else tuple(player_accounts))


def _to_match_progress(row: tuple) -> MatchProgress:
    ballchasing_id, status, render_attempts, error = row
    return MatchProgress(ballchasing_id, MatchStatus(status), render_attempts, error)
