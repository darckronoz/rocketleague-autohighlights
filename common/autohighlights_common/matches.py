"""The matches the pipeline tracks, each one a replay of ballchasing.com, as the `matches` table stores them."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

# The playlists the videos are made of, as ballchasing names them. A video of private matches is one matchup: always the
# same players, 2 on each team, as in ranked-doubles.
RANKED_PLAYLIST = "ranked-doubles"
PRIVATE_PLAYLIST = "private"
PLAYLISTS = (PRIVATE_PLAYLIST, RANKED_PLAYLIST)
PRIVATE_TEAM_SIZE = 2

# A player's account, as their platform and their ID on it: what tells one player from another, as names change and
# repeat.
Account = tuple[str | None, str | None]


class MatchStatus(StrEnum):
    """How far a match got. Once it is rendered, its video's status says the rest."""

    # Saved for later: no video uses it yet.
    PENDING = "pending"
    # A video uses it, so it can be downloaded.
    READY = "ready"
    DOWNLOADED = "downloaded"
    RENDERED = "rendered"
    # A job could not process it. It is no longer in its video.
    FAILED = "failed"


class MatchFolder(StrEnum):
    """A data folder the jobs save files in: a match's replay and render, and a video's edit and thumbnail. Each job
    knows where the folder is on its own machine."""

    REPLAYS = "replays"
    RENDERS = "renders"
    EDITS = "edits"
    THUMBNAILS = "thumbnails"


@dataclass(frozen=True)
class MatchFile:
    """A file a job saved for a match or a video, as stored in the `match_files` and `video_files` tables: its folder
    and its name in it."""

    folder: MatchFolder
    name: str


class JsonbEntry:
    """A dataclass stored as a JSONB object. Keys missing from the stored object take the field default."""

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        return cls(**{field.name: data[field.name] for field in fields(cls) if field.name in data})

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Player(JsonbEntry):
    """A player's account, as ballchasing names it. `videos` stores the one each video is about."""

    name: str
    platform: str | None = None
    platform_id: str | None = None

    @property
    def account(self) -> Account:
        return self.platform, self.platform_id

    @property
    def account_id(self) -> str:
        """The account as `platform:id`, as ballchasing filters replays by it, such as `steam:76561198144145654`."""
        return f"{self.platform}:{self.platform_id}"


@dataclass(frozen=True)
class ProPlayer(Player):
    """A pro player of a match, as stored in the `pro_players` JSONB array.

    Matches scraped before platform IDs were stored only have a name.
    """

    team: str | None = None
    mvp: bool = False
    on_winning_team: bool = False

    def describe(self) -> str:
        return f"{self.name} ({self.platform}, {self.team}{', MVP' if self.mvp else ''})"


@dataclass(frozen=True)
class MatchPlayer(JsonbEntry):
    """A player of the rendered replay, as stored in the `replay_players` JSONB array.

    The name is the one the game shows. `pov` marks the player whose view was recorded. The account is the one
    ballchasing's stats give them, as a Player has it: None for a match rendered before accounts were stored, and for a
    player the stats don't list.
    """

    name: str
    team: str
    pov: bool = False
    platform: str | None = None
    platform_id: str | None = None

    @property
    def account(self) -> Account:
        return self.platform, self.platform_id


def pov_player(players: Iterable[MatchPlayer]) -> MatchPlayer | None:
    """The player whose view was recorded, or None if none of `players` is marked."""
    return next((player for player in players if player.pov), None)


def pov_player_name(players: Iterable[MatchPlayer]) -> str | None:
    """The name the game shows for the player whose view was recorded, or None if none of `players` is marked."""
    player = pov_player(players)
    return player.name if player else None


def shown_name(account: Account, in_game: str, listed_names: Mapping[Account, str]) -> str:
    """The name the channel's text gives a player: the one the scraper's list gives their account, else the one the
    game shows."""
    return listed_names.get(account, in_game)


def pov_shown_name(player: Player, players: Iterable[MatchPlayer], listed_names: Mapping[Account, str]) -> str:
    """The name the channel's text gives `player`, whose view a match of `players` recorded: the one the scraper's list
    gives their account, else the one the game shows, else the one `player` has."""
    in_game = pov_player_name(players)
    return shown_name(player.account, player.name if in_game is None else in_game, listed_names)


def shown_players(player: Player, players: Sequence[MatchPlayer],
                  listed_names: Mapping[Account, str]) -> tuple[MatchPlayer, ...]:
    """The `players` of a match that recorded `player`'s view, in the same order, each with the name the channel gives
    them."""
    return tuple(replace(each, name=pov_shown_name(player, players, listed_names) if each.pov
                         else shown_name(each.account, each.name, listed_names)) for each in players)


@dataclass(frozen=True)
class PlayerStats(JsonbEntry):
    """What a player did in the replay, as stored in the `replay_stats` JSONB object. The platform ID is the one a
    ProPlayer has."""

    platform: str | None
    platform_id: str | None
    team: str
    score: int = 0
    goals: int = 0
    assists: int = 0
    saves: int = 0
    epic_saves: int = 0
    shots: int = 0
    flip_resets: int = 0
    demos_inflicted: int = 0
    demos_taken: int = 0

    @property
    def account(self) -> Account:
        return self.platform, self.platform_id


@dataclass(frozen=True)
class MatchStats:
    """The stats of the replay's players, as stored in the `replay_stats` JSONB object."""

    overtime: bool
    players: tuple[PlayerStats, ...]

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        return cls(data["overtime"], tuple(PlayerStats.from_dict(player) for player in data["players"]))

    def to_dict(self) -> dict:
        return asdict(self)

    def of(self, player: Player) -> PlayerStats | None:
        """The stats of `player`, found by platform ID, or None if they are not in the replay."""
        return next((stats for stats in self.players if stats.account == player.account), None)


@dataclass(frozen=True)
class Eligibility:
    """Which saved replays a new video may use: those played since `since` in one of `playlists`, at least
    `min_seconds` long, with one of the players of `accounts` (as `platform:id`). A private one also needs all its
    players' accounts."""

    accounts: tuple[str, ...]
    playlists: tuple[str, ...]
    since: datetime
    min_seconds: int


@dataclass(frozen=True)
class Replay:
    """A replay as ballchasing lists it, before any video uses it."""

    ballchasing_id: str
    download_url: str
    # The players the renderer can follow: those tagged as pro, and those of the scraper's list.
    pro_players: tuple[ProPlayer, ...]
    playlist: str
    season: int | None
    played_at: datetime
    duration_seconds: int
    # The game it is a replay of: two players who upload the same game make two replays of it.
    rocket_league_id: str | None = None
    # Every player's `account_id`, sorted, or None if ballchasing lists one without a platform ID.
    player_accounts: tuple[str, ...] | None = None


@dataclass(frozen=True)
class SavedReplay:
    """A match, as the scraper chooses it for a video. The playlist is None only for a match saved before 2026-12-16,
    and the accounts for one saved before 2026-12-22 or with a player without a platform ID."""

    match_id: int
    ballchasing_id: UUID
    pro_players: tuple[ProPlayer, ...]
    played_at: datetime
    duration_seconds: int
    playlist: str | None = None
    player_accounts: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Match:
    """A match of a video."""

    id: int
    video_id: int
    ballchasing_id: UUID
    download_url: str
    # The player the video is about, as they played in this match. None only for a match of a video made before
    # platform IDs were stored.
    player: ProPlayer | None
    # Empty until the match is rendered.
    players: tuple[MatchPlayer, ...] = ()
    # None until the match is downloaded, and for the matches downloaded before the stats were stored.
    stats: MatchStats | None = None
    # None only for a match saved before 2026-12-16.
    playlist: str | None = None
    played_at: datetime | None = None

    @property
    def won(self) -> bool:
        """Whether the video's player won it. A draw is not a win."""
        return self.player is not None and self.player.on_winning_team

    @property
    def player_stats(self) -> PlayerStats | None:
        """The stats of the video's player, or None if there are none."""
        return self.stats.of(self.player) if self.stats and self.player else None


@dataclass(frozen=True)
class MatchProgress:
    """What the jobs have written about a match: each run of a job that takes it changes at least one of these, unless
    it failed without touching the match."""

    ballchasing_id: UUID
    status: MatchStatus
    render_attempts: int = 0
    error: str | None = None

    @property
    def label(self) -> str:
        """What the logs call it."""
        return str(self.ballchasing_id)

    @property
    def warning(self) -> None:
        """Only videos have warnings."""
        return None

    @property
    def failed(self) -> bool:
        return self.status == MatchStatus.FAILED
