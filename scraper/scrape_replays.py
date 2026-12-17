"""Find the replays of new videos: each joins several matches of one pro player, from the current season on
ballchasing.com. The replays that can't make a video yet are saved as pending matches, for a later run."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from itertools import islice

import requests

from autohighlights_common.ballchasing import create_session, ping
from autohighlights_common.jobs import (
    ORCHESTRATOR_HINT,
    JobExit,
    counted,
    exit_job,
    exit_on_error,
    parse_count,
    parse_job_arguments,
    require_env,
)
from autohighlights_common.matches import Replay, SavedReplay
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import ScraperJobSettings, ScraperSettings
from autohighlights_common.videos import IncompleteVideo

from ballchasing import iter_season_replays
from grouping import VideoRules, choose_replays, iter_videos, replays_of, total_seconds

REPLAY_PAGE_URL = "https://ballchasing.com/replay"


class SeasonReplays:
    """The replays of the current season that no video uses yet. It reads ballchasing's list, newest first, only as far
    as it is asked for, and saves each new replay it reads."""

    def __init__(self, matches: MatchRepository, listed: Iterable[Replay], settings: ScraperSettings, now: datetime):
        self.saved = 0
        self._matches = matches
        self._listed = iter(listed)
        self._settings = settings
        self._recent_since = now - timedelta(days=settings.days_back)
        self._season: int | None = None

    def recent(self) -> list[SavedReplay]:
        """Those of the last days that the settings say, newest first."""
        if self._season is None:
            for replay in self._listed:
                self._save(replay)
                if replay.played_at < self._recent_since:
                    break
        return [replay for replay in self._unused() if replay.played_at >= self._recent_since]

    def all(self) -> list[SavedReplay]:
        """Those of the whole season, newest first."""
        for replay in self._listed:
            self._save(replay)
        return self._unused()

    def _save(self, replay: Replay) -> None:
        self._season = replay.season
        if replay.duration_seconds >= self._settings.min_match_seconds and self._matches.save_replay(replay):
            self.saved += 1

    def _unused(self) -> list[SavedReplay]:
        if self._season is None:
            return []
        return [replay for replay in self._matches.unused_replays(self._season, self._settings.playlist)
                if replay.duration_seconds >= self._settings.min_match_seconds]


def scrape_count() -> int:
    """How many videos a run finds replays for, from SCRAPE_COUNT."""
    try:
        return parse_count("SCRAPE_COUNT", require_env("SCRAPE_COUNT", ORCHESTRATOR_HINT))
    except ValueError as error:
        exit_job(JobExit.SETUP, str(error))


def find_videos(matches: MatchRepository, season: SeasonReplays, rules: VideoRules, count: int) -> int:
    """Get up to `count` videos ready to download. The videos that lost a match go first. Then new ones, from the
    recent replays, and only if those are not enough, from the whole season's. Returns how many it got ready."""
    found = 0
    for video in matches.incomplete_videos():
        if found == count:
            break
        found += repair(video, matches, season, rules)
    for unused in (season.recent, season.all):
        if found == count:
            break
        for video in islice(iter_videos(unused(), rules), count - found):
            video_id = matches.create_video(video.player, match_ids(video.replays))
            report(f"Video:    {video_id} ({video.player.name})", video.replays)
            found += 1
    return found


def repair(video: IncompleteVideo, matches: MatchRepository, season: SeasonReplays, rules: VideoRules) -> bool:
    """Give the video other replays of its player for the match it lost. Without any that fit, it goes on as it is if
    it still follows the rules. Otherwise its matches are let go, for another video. Returns whether it goes on."""
    added = choose_replays(replays_of(video.player.account, season.all()), rules, kept=video.replays) or ()
    if not added and not rules.allow(video.replays):
        matches.release_video(video.id)
        print(f"Dropped:  video {video.label} lost a match, and no other replay of its player makes up for it. "
              f"{counted(len(video.replays), 'match waits', 'matches wait')} for another video.\n")
        return False
    matches.repair_video(video.id, match_ids(added))
    report(f"Repaired: {video.label}, with {counted(len(added), 'new match', 'new matches')}", (*video.replays, *added))
    return True


def match_ids(replays: Sequence[SavedReplay]) -> list[int]:
    return [replay.match_id for replay in replays]


def report(what: str, replays: Sequence[SavedReplay]) -> None:
    print(f"{what}: {counted(len(replays), 'match', 'matches')}, {length(total_seconds(replays))}")
    for replay in replays:
        print(f"Match:    {replay.played_at.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC, "
              f"{length(replay.duration_seconds)}, {REPLAY_PAGE_URL}/{replay.ballchasing_id}")
    print()


def length(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02}"


def summary(found: int, count: int, settings: ScraperSettings) -> str:
    """The run's last line, which the orchestrator shows when it found fewer videos than asked for."""
    if found == count:
        return f"Found:    the replays of {counted(found, 'video')}."
    why = (f"no{' other' if found else ''} player has {settings.min_matches} to {settings.max_matches} unused "
           f"{settings.playlist} replays of this season that last {settings.min_video_minutes} to "
           f"{settings.max_video_minutes} minutes together.")
    return f"Found the replays of {found} of {counted(count, 'video')}: {why}"


def check_ready(session: requests.Session) -> None:
    """Connect to the DB and make sure ballchasing accepts the token, without saving any replay. SCRAPE_COUNT is left
    out: the orchestrator sets it for each run."""
    with exit_on_error():
        MatchRepository.check_connection()
        ping(session)
    print("Ready:    the DB and ballchasing accept the settings.")


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = ScraperJobSettings.from_env().scraper
    session = create_session(require_env("BALLCHASING_API_TOKEN"))
    if check:
        check_ready(session)
        return
    count = scrape_count()
    repository = MatchRepository.from_env()

    with exit_on_error(), repository as matches:
        season = SeasonReplays(matches, iter_season_replays(session, settings.playlist), settings,
                               datetime.now(timezone.utc))
        found = find_videos(matches, season, VideoRules.from_settings(settings), count)
        waiting = matches.count_unused_replays()

    print(f"Saved:    {counted(season.saved, 'new replay')}. "
          f"{counted(waiting, 'replay waits', 'replays wait')} for more of the same player.")
    print(summary(found, count, settings))


if __name__ == "__main__":
    main()
