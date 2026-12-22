"""ballchasing.com API helpers to find the replays of the listed players."""

import time
from collections.abc import Callable, Collection, Iterator, Sequence
from datetime import datetime, timezone

import requests

from autohighlights_common.ballchasing import API_BASE_URL, TIMEOUT_SECONDS
from autohighlights_common.matches import PRIVATE_PLAYLIST, PRIVATE_TEAM_SIZE, Player, ProPlayer, Replay

PAGE_SIZE = 200
TEAMS = ("blue", "orange")
# ballchasing's free tier takes 2 calls a second, and 500 an hour.
SECONDS_BETWEEN_REQUESTS = 0.5


class Throttle:
    """Keeps at least `seconds` between the starts of two requests."""

    def __init__(self, seconds: float = SECONDS_BETWEEN_REQUESTS, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._seconds = seconds
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        """Wait until the next request may start."""
        if self._last is not None and (left := self._last + self._seconds - self._clock()) > 0:
            self._sleep(left)
        self._last = self._clock()


def iter_player_replays(session: requests.Session, throttle: Throttle, player: Player, playlists: Sequence[str],
                        since: datetime, listed: Collection[str]) -> Iterator[Replay]:
    """Yield the replays of `player` in `playlists` played since `since`, newest first. `listed` are the `account_id`s
    of the listed players, who count as pros. Asks ballchasing for a page only once the one before is used up."""
    url: str | None = f"{API_BASE_URL}/replays"
    params: list[tuple[str, str | int]] | None = [
        # One player per request: ballchasing doesn't say whether several mean any or all of them.
        ("player-id", player.account_id),
        *(("playlist", playlist) for playlist in playlists),
        ("replay-date-after", rfc3339(since)),
        ("sort-by", "replay-date"),
        ("sort-dir", "desc"),
        ("count", PAGE_SIZE),
    ]
    while url:
        throttle.wait()
        response = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        page = response.json()
        for replay in page.get("list") or []:
            if parsed := parse_replay(replay, listed, playlists):
                yield parsed
        url = page.get("next")
        params = None  # the `next` URL already carries the filters


def rfc3339(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_replay(replay: dict, listed: Collection[str], playlists: Collection[str]) -> Replay | None:
    """The replay as ballchasing lists it, or None if no video can use it: without a length, of a playlist the
    settings leave out, without a player the renderer could follow, which it finds by platform ID, or private without
    2 players on each team whose accounts ballchasing knows."""
    playlist = replay.get("playlist_id")
    if playlist not in playlists or "duration" not in replay:
        return None
    accounts = player_accounts(replay)
    if playlist == PRIVATE_PLAYLIST and not (accounts and all(
            len(replay.get(team, {}).get("players", [])) == PRIVATE_TEAM_SIZE for team in TEAMS)):
        return None
    pros = tuple(pro for pro in pro_players(replay, listed) if pro.platform and pro.platform_id)
    if not pros:
        return None
    return Replay(
        ballchasing_id=replay["id"],
        download_url=f"{API_BASE_URL}/replays/{replay['id']}/file",
        pro_players=pros,
        playlist=playlist,
        season=replay.get("season"),
        played_at=parse_date(replay["date"]),
        duration_seconds=replay["duration"],
        rocket_league_id=replay.get("rocket_league_id"),
        player_accounts=accounts,
    )


def parse_date(date: str) -> datetime:
    """The game's date. Some replays don't say their time zone: theirs is read as UTC."""
    parsed = datetime.fromisoformat(date)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def account_id(player: dict) -> str | None:
    """The player's `account_id`, or None if ballchasing lists them without a platform ID."""
    platform, platform_id = player.get("id", {}).get("platform"), player.get("id", {}).get("id")
    return Player("", platform, platform_id).account_id if platform and platform_id else None


def player_accounts(replay: dict) -> tuple[str, ...] | None:
    """Every player's `account_id`, sorted, or None if one of them has none."""
    accounts = [account_id(player) for team in TEAMS for player in replay.get(team, {}).get("players", [])]
    return tuple(sorted(accounts)) if accounts and None not in accounts else None


def pro_players(replay: dict, listed: Collection[str]) -> list[ProPlayer]:
    """The replay's pro players in ballchasing's order, blue team first: those it tags as pro, and the listed ones.

    ballchasing leaves out `goals`, `mvp` and `pro` when they are zero or false.
    """
    goals = {team: replay.get(team, {}).get("goals", 0) for team in TEAMS}
    winner = None if goals["blue"] == goals["orange"] else max(goals, key=goals.get)
    return [
        ProPlayer(
            name=player["name"],
            platform=player.get("id", {}).get("platform"),
            platform_id=player.get("id", {}).get("id"),
            team=team,
            mvp=player.get("mvp", False),
            on_winning_team=team == winner,
        )
        for team in TEAMS
        for player in replay.get(team, {}).get("players", [])
        if player.get("pro") or account_id(player) in listed
    ]
