"""Find the replays of new videos on ballchasing.com: each joins several matches of one player of the settings' list,
all of one playlist. The replays that can't make a video yet are saved as pending matches, for a later run."""

from collections.abc import Iterable, Mapping, Sequence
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
from autohighlights_common.matches import Account, Replay, SavedReplay
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import ScraperJobSettings, ScraperSettings
from autohighlights_common.videos import IncompleteVideo

from ballchasing import Throttle, iter_player_replays
from grouping import Rotation, VideoRules, choose_for, iter_videos, replays_of, total_seconds

REPLAY_PAGE_URL = "https://ballchasing.com/replay"


class ListedReplays:
    """The replays that no video uses yet and a new video may use, of the listed players. It reads each player's list
    from ballchasing, newest first, only as far as it is asked for, and saves each new replay it reads."""

    def __init__(self, matches: MatchRepository, lists: Mapping[Account, Iterable[Replay]], settings: ScraperSettings,
                 now: datetime):
        self.saved = 0
        self._matches = matches
        self._lists = {account: iter(listed) for account, listed in lists.items()}
        self._settings = settings
        self._recent_since = max(settings.since_time, now - timedelta(days=settings.days_back))
        self._read_recent: set[Account] = set()

    def recent(self) -> list[SavedReplay]:
        """Those of the last days that the settings say, newest first."""
        for account, listed in self._lists.items():
            if account in self._read_recent:
                continue
            self._read_recent.add(account)
            for replay in listed:
                self._save(replay)
                if replay.played_at < self._recent_since:
                    break
        return [replay for replay in self._unused() if replay.played_at >= self._recent_since]

    def all(self, accounts: Iterable[Account] | None = None) -> list[SavedReplay]:
        """Those since the settings' date, newest first, once the whole list of each player of `accounts`, or of every
        player, is read."""
        for account in self._lists if accounts is None else accounts:
            for replay in self._lists[account]:
                self._save(replay)
        return self._unused()

    def _save(self, replay: Replay) -> None:
        if replay.duration_seconds >= self._settings.min_match_seconds and self._matches.save_replay(replay):
            self.saved += 1

    def _unused(self) -> list[SavedReplay]:
        return self._matches.unused_replays(self._settings.eligibility)


def scrape_count() -> int:
    """How many videos a run finds replays for, from SCRAPE_COUNT."""
    try:
        return parse_count("SCRAPE_COUNT", require_env("SCRAPE_COUNT", ORCHESTRATOR_HINT))
    except ValueError as error:
        exit_job(JobExit.SETUP, str(error))


def find_videos(matches: MatchRepository, replays: ListedReplays, rotation: Rotation, settings: ScraperSettings,
                count: int) -> int:
    """Get up to `count` videos ready to download. The videos that lost a match go first. Then new ones: from the
    recent replays of each playlist, in the settings' order, and only if those are not enough, from those of each
    playlist since the settings' date. The players take turns in `rotation`. Returns how many it got ready."""
    rules = VideoRules.from_settings(settings)
    found = 0
    for video in matches.incomplete_videos():
        if found == count:
            break
        found += repair(video, matches, replays, rules, settings)
    for unused in (replays.recent, replays.all):
        for playlist in settings.playlists:
            if found == count:
                return found
            for video in islice(iter_videos(rotation, unused(), rules, playlist), count - found):
                video_id = matches.create_video(video.player, match_ids(video.replays))
                report(f"Video:    {video_id} ({video.listed.name}, {video.playlist})", video.replays)
                found += 1
    return found


def repair(video: IncompleteVideo, matches: MatchRepository, replays: ListedReplays, rules: VideoRules,
           settings: ScraperSettings) -> bool:
    """Give the video other replays for the match it lost, chosen as its own were. Without any that fit, it goes on as
    it is if it still follows the rules. Otherwise its matches are let go, for another video. Returns whether it goes
    on."""
    added = replacements(video, replays, rules, settings) or ()
    if not added and not rules.allow(video.replays):
        matches.release_video(video.id)
        print(f"Dropped:  video {video.label} lost a match, and no other replay of its player makes up for it. "
              f"{counted(len(video.replays), 'match waits', 'matches wait')} for another video.\n")
        return False
    matches.repair_video(video.id, match_ids(added))
    report(f"Repaired: {video.label}, with {counted(len(added), 'new match', 'new matches')}", (*video.replays, *added))
    return True


def replacements(video: IncompleteVideo, replays: ListedReplays, rules: VideoRules,
                 settings: ScraperSettings) -> tuple[SavedReplay, ...] | None:
    """The replays to add to the video: of its player and its playlist, and for a private one of its matchup, or None
    if none fit, or once its player or its playlist is left out of the settings."""
    account = video.player.account
    if account not in {player.account for player in settings.listed_players}:
        return None
    playlists = {replay.playlist for replay in video.replays}
    if len(playlists) != 1:
        return None
    [playlist] = playlists
    if playlist not in settings.playlists:
        return None
    available = [replay for replay in replays_of(account, replays.all([account])) if replay.playlist == playlist]
    return choose_for(playlist, available, rules, kept=video.replays)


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
    why = (f"no{' other' if found else ''} listed player has {settings.min_matches} to {settings.max_matches} unused "
           f"{' or '.join(settings.playlists)} replays since {settings.since} that last {settings.min_video_minutes} "
           f"to {settings.max_video_minutes} minutes together.")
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
        throttle = Throttle()
        players = settings.listed_players
        lists = {player.account: iter_player_replays(session, throttle, player, settings.playlists,
                                                     settings.since_time, settings.eligibility.accounts)
                 for player in players}
        replays = ListedReplays(matches, lists, settings, datetime.now(timezone.utc))
        found = find_videos(matches, replays, Rotation(players, matches.last_videos()), settings, count)
        waiting = matches.count_unused_replays(settings.eligibility)

    print(f"Saved:    {counted(replays.saved, 'new replay')}. "
          f"{counted(waiting, 'replay waits', 'replays wait')} for more of the same player.")
    print(summary(found, count, settings))


if __name__ == "__main__":
    main()
