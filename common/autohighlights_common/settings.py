"""The jobs' settings. The orchestrator reads them from settings.toml at the repo root, checks them with these models,
and passes each job the sections it reads as JSON in an environment variable, such as EDITOR_SETTINGS. The job reads
them back with the same models, so a setting is checked the same way on both sides.

Every setting is required: settings.toml lists them all, and settings.example.toml holds their defaults.
"""

import os
import re
from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from types import MappingProxyType
from typing import Annotated, ClassVar, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator, model_validator

from autohighlights_common.jobs import ORCHESTRATOR_HINT, JobExit, exit_job
from autohighlights_common.matches import PRIVATE_PLAYLIST, RANKED_PLAYLIST, Account, Eligibility, Player

# YouTube's limits, which the DB checks too.
MAX_TITLE_LENGTH = 100
MAX_DESCRIPTION_BYTES = 5000
# A {placeholder} in a text, which the job fills in.
PLACEHOLDER = re.compile(r"\{(\w*)\}")
# The longest caption of a short on Instagram Reels and TikTok, in UTF-16 code units. Instagram's API takes 2,200
# characters, and TikTok's 2,200 UTF-16 code units (its app 4,000), as their references said in December 2026.
MAX_CAPTION_LENGTH = 2000
# The most hashtags a short has on each platform. YouTube ignores every hashtag of a video that has more than 60, and
# Instagram's app has taken at most 5 since December 2025, though its API reference still says 30.
MAX_SHORT_HASHTAGS = 4
# A hashtag: # and then letters, digits or underscores.
HASHTAG = re.compile(r"#\w+")
# The fewest chapters YouTube splits a video into, as its help said in December 2026. A top has one per goal.
MIN_CHAPTERS = 3
# The longest player name a short's fallback caption is checked for: the longest name Steam allows.
LONGEST_PLAYER_NAME = 32
# The most goals a short's titles are checked for: two digits.
LARGEST_SHORT_COUNT = 99
# The longest short the platforms take: YouTube Shorts, Instagram Reels and TikTok.
MAX_SHORT_SECONDS = 60
# The highest frame rate of a short.
MAX_SHORT_FPS = 60
# How much shorter than max_seconds a play at its shortest build-up must be, for the frame grid and the sound.
SHORTEST_PLAY_HEADROOM_SECONDS = 1
# The most of the short's height above its label, and of its width beside it, in percent. A label within them stays above
# the gameplay, which starts 34% down a 9:16 short.
MAX_LABEL_MARGIN_PERCENT = 25
# libx264's presets, fastest first.
X264_PRESETS = Literal["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow",
                       "placebo"]
# The playlists the videos are made of, as ballchasing names them: the texts say only what is true of these two.
Playlist = Literal[PRIVATE_PLAYLIST, RANKED_PLAYLIST]
# The platforms the renderer can find a player of in a replay, as ballchasing names them.
PLATFORMS = ("steam", "epic", "ps4", "xbox", "switch")
# A player of the scraper's list: `name | platform:id`, with spaces around the bar allowed.
LISTED_PLAYER = re.compile(r"\s*(?P<name>[^|\s](?:[^|]*[^|\s])?)\s*\|\s*(?P<platform>[^:|\s]+):(?P<id>[^|\s]+)\s*")

Text = Annotated[str, Field(min_length=1)]
PositiveInt = Annotated[int, Field(ge=1)]
NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveFloat = Annotated[float, Field(gt=0)]
# libx264's quality, from 0 (lossless) to 51.
Crf = Annotated[int, Field(ge=0, le=51)]
AudioBitrateKbps = Annotated[int, Field(ge=32, le=512)]
LabelMarginPercent = Annotated[int, Field(ge=0, le=MAX_LABEL_MARGIN_PERCENT)]


def utf16_length(text: str) -> int:
    """How long `text` is in UTF-16 code units, as Windows and TikTok count it: a character outside the Basic
    Multilingual Plane, such as most emojis, counts as 2."""
    return len(text.encode("utf-16-le")) // 2


def check_placeholders(text: str, allowed: Collection[str], required: Collection[str] = ()) -> str:
    """`text` if each {placeholder} in it is one of `allowed`, those in `required` are all there, and it has no other
    braces. Raises ValueError that says what is wrong otherwise."""
    found = PLACEHOLDER.findall(text)
    if unknown := sorted({name for name in found if name not in allowed}):
        names = ", ".join(f"{{{name}}}" for name in unknown)
        usable = ", ".join(f"{{{name}}}" for name in sorted(allowed)) or "none"
        raise ValueError(f"unknown placeholder {names} in {text!r}. It can use: {usable}")
    if missing := sorted(set(required) - set(found)):
        raise ValueError(f"{', '.join(f'{{{name}}}' for name in missing)} is missing from {text!r}")
    if set("{}") & set(PLACEHOLDER.sub("", text)):
        raise ValueError(f"{text!r} has a brace that is not part of a placeholder")
    return text


def without_angle_brackets(text: str) -> str:
    """`text`, if it has neither < nor >, which YouTube refuses in a title or description. Raises ValueError
    otherwise."""
    if "<" in text or ">" in text:
        raise ValueError(f"YouTube refuses < and > in titles and descriptions: {text!r}")
    return text


def without_hashtags(text: str) -> str:
    """`text`, if it has no #: a short's hashtags come only from the hashtag lists of the settings, so each platform
    gets no more than it takes. Raises ValueError otherwise."""
    if "#" in text:
        raise ValueError(f"hashtags go in the hashtag lists, not in {text!r}")
    return text


def fill(text: str, **values: object) -> str:
    """`text` with each {placeholder} named in `values` replaced by its value, in one pass: a value is never filled in
    again."""
    return PLACEHOLDER.sub(lambda found: str(values[found[1]]) if found[1] in values else found[0], text)


def words_in(text: str, words: Collection[str]) -> list[str]:
    """Those of `words` that `text` has, as whole words, in any case."""
    return [word for word in words if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE)]


def paragraphs(*texts: str) -> str:
    """The texts that aren't empty, with a blank line between each two."""
    return "\n\n".join(text for text in texts if text)


def short_description(caption: str, hashtags: Sequence[str]) -> str:
    """A short's YouTube description: its caption, then its YouTube hashtags."""
    return paragraphs(caption, " ".join(hashtags))


def short_caption(title: str, caption: str, hashtags: Sequence[str]) -> str:
    """A short's caption on Instagram Reels or TikTok: its title, its caption, then that platform's hashtags."""
    return paragraphs(title, caption, " ".join(hashtags))


def check_aspect_ratio(width: int, height: int, across: int, down: int, what: str, examples: str) -> None:
    """Raises ValueError unless `width` x `height` is `across`:`down` with even sides, which H.264's colour subsampling
    needs. `examples` are sizes that are."""
    if width * down != height * across or width % 2 or height % 2:
        raise ValueError(f"{what} {width}x{height} must be {across}:{down} with even sides, such as {examples}")


def check_16_by_9(width: int, height: int, what: str) -> None:
    """Raises ValueError unless `width` x `height` is 16:9 with even sides, which the overlay pages' layout needs
    too."""
    check_aspect_ratio(width, height, 16, 9, what, "1280x720 or 2560x1440")


def error_details(error: ValidationError, messages: Mapping[str, str] = MappingProxyType({})) -> list[tuple[str, str]]:
    """Each problem pydantic found, as where it is, such as `editor.crf`, or "" for the whole model, and what is
    wrong. `messages` replaces pydantic's message for the error types it has, such as "missing"."""
    return [
        (".".join(str(part) for part in detail["loc"]),
         messages.get(detail["type"]) or detail["msg"].removeprefix("Value error, "))
        for detail in error.errors(include_url=False)
    ]


def describe_errors(error: ValidationError) -> list[str]:
    """Each problem pydantic found, as `where.it.is: what is wrong`."""
    return [f"{where}: {message}" if where else message for where, message in error_details(error)]


class Section(BaseModel):
    """A section of settings.toml. Every setting is required, an unknown one is refused, and the values are taken as
    they are written: 20, not "20". Once read, they can't change."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class ChannelSettings(Section):
    # The videos' language: YouTube's default language for each video, and the overlay pages' lang.
    language: Annotated[str, Field(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")]


def listed_player(entry: str) -> Player:
    """A player of the scraper's list, written as `name | platform:id`. Raises ValueError that says what is wrong
    otherwise."""
    found = LISTED_PLAYER.fullmatch(entry)
    if not found:
        raise ValueError(f"{entry!r} must be \"name | platform:id\", such as \"Zen | steam:76561198144145654\"")
    if found["platform"] not in PLATFORMS:
        raise ValueError(f"unknown platform {found['platform']!r} in {entry!r}. Use one of: {', '.join(PLATFORMS)}")
    return Player(found["name"], found["platform"], found["id"])


class ScraperSettings(Section):
    # Who the videos can be about, as "name | platform:id". The ID finds them, and the name is the one the texts give
    # them.
    players: Annotated[list[str], Field(min_length=1)]
    # ballchasing's playlists, in order of preference.
    playlists: Annotated[list[Playlist], Field(min_length=1)]
    # Older games are never used, as YYYY-MM-DD, from midnight UTC.
    since: str
    # The replays of these last days go first. The older ones, back to `since`, come after.
    days_back: PositiveInt
    # How long a video lasts and how many matches of its player it joins. More than 6 would take too long to choose.
    min_video_minutes: PositiveInt
    max_video_minutes: PositiveInt
    min_matches: Annotated[int, Field(ge=2)]
    max_matches: Annotated[int, Field(ge=2, le=6)]
    min_match_seconds: Annotated[int, Field(ge=30)]

    @field_validator("players")
    @classmethod
    def players_are_listed_once(cls, players: list[str]) -> list[str]:
        accounts = [listed_player(entry).account_id for entry in players]
        if repeated := sorted({account for account in accounts if accounts.count(account) > 1}):
            raise ValueError(f"players appear more than once: {', '.join(repeated)}")
        return players

    @field_validator("playlists")
    @classmethod
    def playlists_are_listed_once(cls, playlists: list[str]) -> list[str]:
        if repeated := sorted({playlist for playlist in playlists if playlists.count(playlist) > 1}):
            raise ValueError(f"playlists appear more than once: {', '.join(repeated)}")
        return playlists

    @field_validator("since")
    @classmethod
    def since_is_a_date(cls, since: str) -> str:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
                raise ValueError
            date.fromisoformat(since)
        except ValueError:
            raise ValueError(f"invalid date {since!r}. Use YYYY-MM-DD, such as 2026-01-01") from None
        return since

    @model_validator(mode="after")
    def videos_are_possible(self) -> Self:
        if self.min_video_minutes >= self.max_video_minutes:
            raise ValueError(f"min_video_minutes ({self.min_video_minutes}) must be less than max_video_minutes "
                             f"({self.max_video_minutes})")
        if self.min_matches > self.max_matches:
            raise ValueError(f"min_matches ({self.min_matches}) must not be more than max_matches "
                             f"({self.max_matches})")
        if self.min_matches * self.min_match_seconds >= self.max_video_minutes * 60:
            raise ValueError(f"{self.min_matches} matches of at least {self.min_match_seconds} s don't fit in "
                             f"max_video_minutes ({self.max_video_minutes})")
        return self

    @property
    def listed_players(self) -> tuple[Player, ...]:
        """The players of the list, in its order, with the names it gives them."""
        return tuple(listed_player(entry) for entry in self.players)

    @property
    def listed_names(self) -> dict[Account, str]:
        """The name the list gives each account."""
        return {player.account: player.name for player in self.listed_players}

    @property
    def since_time(self) -> datetime:
        return datetime.combine(date.fromisoformat(self.since), time(), tzinfo=timezone.utc)

    @property
    def eligibility(self) -> Eligibility:
        return Eligibility(tuple(player.account_id for player in self.listed_players), tuple(self.playlists),
                           self.since_time, self.min_match_seconds)


class RendererSettings(Section):
    video_width: Annotated[int, Field(ge=1280, le=3840)]
    video_height: Annotated[int, Field(ge=720, le=2160)]
    fps: Annotated[int, Field(ge=24, le=240)]
    max_attempts: PositiveInt
    min_free_disk_gb: PositiveInt
    sound_check_seconds: PositiveInt
    max_replay_minutes: PositiveInt
    min_aerial_height: Annotated[float, Field(ge=0)]

    @model_validator(mode="after")
    def video_is_16_by_9(self) -> Self:
        check_16_by_9(self.video_width, self.video_height, "The video size")
        return self

    @property
    def max_replay_seconds(self) -> int:
        return self.max_replay_minutes * 60


class OverlayTexts(Section):
    # The intro: which match of the video it is, each team's tag, the header with the team size for each playlist, the
    # POV player's name in the header and next to it.
    match_number: Text
    blue_team: Text
    orange_team: Text
    ranked_header: Text
    private_header: Text
    pov_header: Text
    pov_tag: Text
    versus: Text
    # The end card: the 4 ranks on the ladder, lowest first, and the call to subscribe.
    ranks: Annotated[list[Text], Field(min_length=4, max_length=4)]
    subscribe_title: Text
    promise: Text
    subscribe_button: Text
    subscribed_button: Text
    # The HUD, in place of the boost of a player without a car.
    demolished: Text
    # The card on each goal of a top: its place.
    top_place: Text
    # The word on the transition to a goal's replay, which stays as a small tag.
    replay_tag: Text

    @field_validator("match_number")
    @classmethod
    def match_number_placeholders(cls, text: str) -> str:
        return check_placeholders(text, {"number", "total"}, {"number"})

    @field_validator("top_place")
    @classmethod
    def top_place_placeholders(cls, text: str) -> str:
        return check_placeholders(text, {"place"}, {"place"})

    @field_validator("ranked_header", "private_header")
    @classmethod
    def header_placeholders(cls, text: str) -> str:
        return check_placeholders(text, {"size"})

    @property
    def headers(self) -> dict[str, str]:
        """The intro's header for the matches of each playlist, by the playlist."""
        return {RANKED_PLAYLIST: self.ranked_header, PRIVATE_PLAYLIST: self.private_header}

    @field_validator("pov_header")
    @classmethod
    def pov_header_placeholders(cls, text: str) -> str:
        return check_placeholders(text, {"name"}, {"name"})

    @field_validator("promise")
    @classmethod
    def promise_placeholders(cls, text: str) -> str:
        return check_placeholders(text, {"rank"})

    @field_validator("blue_team", "orange_team", "pov_tag", "versus", "subscribe_title", "subscribe_button",
                     "subscribed_button", "demolished", "replay_tag")
    @classmethod
    def no_placeholders(cls, text: str) -> str:
        return check_placeholders(text, ())

    @field_validator("ranks")
    @classmethod
    def ranks_without_placeholders(cls, ranks: list[str]) -> list[str]:
        return [check_placeholders(rank, ()) for rank in ranks]


class EditorSettings(Section):
    crf: Crf
    preset: X264_PRESETS
    audio_bitrate_kbps: AudioBitrateKbps
    audio_fade_seconds: Annotated[float, Field(gt=0, le=5)]
    hud_fade_seconds: Annotated[float, Field(gt=0, le=5)]
    min_demolished_seconds: PositiveFloat
    texts: OverlayTexts


class ShortsSettings(Section):
    """The vertical shorts: one per match of a video, made of the goals its player scored in it. Lengths are in
    seconds."""

    enabled: bool
    min_seconds: PositiveInt
    max_seconds: Annotated[int, Field(ge=1, le=MAX_SHORT_SECONDS)]
    # A play's window around its goal.
    seconds_before: PositiveFloat
    seconds_after: PositiveFloat
    # The shortest build-up before a goal, when a short too long is trimmed to fit.
    min_build_up_seconds: PositiveFloat
    # A play starts at least this long after the previous goal of its match, past the goal explosion and the kickoff
    # countdown.
    previous_goal_gap_seconds: Annotated[float, Field(ge=0)]
    width: Annotated[int, Field(ge=720, le=2160)]
    height: Annotated[int, Field(ge=1280, le=3840)]
    # The short keeps the render's frame rate, up to this.
    max_fps: Annotated[int, Field(ge=24, le=MAX_SHORT_FPS)]
    # The label above the gameplay, with the POV player's name as {name}. Empty: no label.
    label: str
    # The label stays this far from the top, and from each side, in percent of the short's height and width.
    safe_top_percent: LabelMarginPercent
    safe_side_percent: LabelMarginPercent
    crf: Crf
    preset: X264_PRESETS
    audio_bitrate_kbps: AudioBitrateKbps
    # The game sound fades in and out at the start and end of each play.
    audio_fade_seconds: Annotated[float, Field(gt=0, le=1)]
    # A short that keeps hitting temporary errors is given up after this many tries.
    max_attempts: PositiveInt

    @field_validator("label")
    @classmethod
    def label_placeholders(cls, label: str) -> str:
        return check_placeholders(label, {"name"})

    @model_validator(mode="after")
    def plays_fit(self) -> Self:
        if self.min_seconds > self.max_seconds:
            raise ValueError(f"min_seconds ({self.min_seconds}) must not be more than max_seconds "
                             f"({self.max_seconds})")
        if self.seconds_before + self.seconds_after > self.max_seconds:
            raise ValueError(f"a play of seconds_before ({self.seconds_before:g}) and seconds_after "
                             f"({self.seconds_after:g}) must fit in max_seconds ({self.max_seconds})")
        if self.min_build_up_seconds > self.seconds_before:
            raise ValueError(f"min_build_up_seconds ({self.min_build_up_seconds:g}) must not be more than "
                             f"seconds_before ({self.seconds_before:g})")
        if self.min_build_up_seconds + self.seconds_after > self.max_seconds - SHORTEST_PLAY_HEADROOM_SECONDS:
            raise ValueError(f"the shortest play, of min_build_up_seconds ({self.min_build_up_seconds:g}) and "
                             f"seconds_after ({self.seconds_after:g}), must be at least "
                             f"{SHORTEST_PLAY_HEADROOM_SECONDS} s under max_seconds ({self.max_seconds})")
        check_aspect_ratio(self.width, self.height, 9, 16, "The short's size", "720x1280 or 1080x1920")
        return self


class TopSettings(Section):
    """The "Top 20 goals" videos, made of the best goals of the uploaded videos."""

    # Whether the runs make tops.
    enabled: bool
    # How many goals a top has.
    goals: Annotated[int, Field(ge=MIN_CHAPTERS)]
    # A top is picked once this many goals wait for one.
    goals_to_pick_from: PositiveInt
    # A run leaves the top for the next one once this many of its recordings failed for good.
    max_failed_goals: PositiveInt
    # How much play the clip from the scorer's view shows before the goal.
    seconds_before: Annotated[float, Field(ge=5, le=60)]
    # How much play the replay shows before the scorer's last hit, or before the goal if that hit isn't known.
    replay_seconds_before_hit: Annotated[float, Field(gt=0, le=8)]
    # The replay is in slow motion this long before and after that hit, and before and after the goal.
    slow_seconds_around: Annotated[float, Field(gt=0, le=2)]

    @model_validator(mode="after")
    def enough_to_pick_from(self) -> Self:
        if self.goals_to_pick_from < self.goals:
            raise ValueError(f"goals_to_pick_from ({self.goals_to_pick_from}) must be at least goals ({self.goals})")
        return self


class MomentRules(Section):
    """What the thumbnail's moment needs. Distances are in Unreal units, between the centres of the car and the ball."""

    contact_distance: PositiveFloat
    hit_window_seconds: PositiveFloat
    min_ball_distance: Annotated[float, Field(ge=0)]
    max_ball_distance: PositiveFloat
    max_front_degrees: Annotated[float, Field(gt=0, le=180)]
    min_air_height: Annotated[float, Field(ge=0)]
    max_car_over_ball: Annotated[float, Field(ge=0)]

    @model_validator(mode="after")
    def ball_distance_range(self) -> Self:
        if self.min_ball_distance >= self.max_ball_distance:
            raise ValueError(f"min_ball_distance ({self.min_ball_distance}) must be less than max_ball_distance "
                             f"({self.max_ball_distance})")
        return self


class LlmSettings(Section):
    # A model of Ollama's library, such as gemma3:4b.
    model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")]
    retries: NonNegativeInt
    banned_words: list[Text]


# What each list of a short's titles may say: the player's name as {name}, how many goals the short has as {goals},
# and the kind of match as {mode}.
SHORT_PHRASE_PLACEHOLDERS = {
    "one_goal_phrases": {"name", "mode"},
    "several_goals_phrases": {"name", "goals", "mode"},
}


def check_hashtags(hashtags: list[str]) -> list[str]:
    """`hashtags`, if each is # and then letters, digits or underscores, and none repeats in any case. Raises ValueError
    otherwise."""
    if wrong := [hashtag for hashtag in hashtags if not HASHTAG.fullmatch(hashtag)]:
        raise ValueError(f"{', '.join(map(repr, wrong))} must be # and then letters, digits or underscores")
    folded = [hashtag.casefold() for hashtag in hashtags]
    if repeated := sorted({hashtag for hashtag in hashtags if folded.count(hashtag.casefold()) > 1}):
        raise ValueError(f"hashtags appear more than once: {', '.join(repeated)}")
    return hashtags


class ShortsMetadataSettings(Section):
    """The text of each short, for YouTube Shorts, Instagram Reels and TikTok. An LLM writes it, in the style of these
    phrases and this caption, which are its text when the LLM writes nothing usable. Each kind of match adds its own
    hashtags (see KindSettings)."""

    # Titles for a short of one goal, and of several goals, all from one match. Each has {name} exactly once.
    one_goal_phrases: Annotated[list[str], Field(min_length=1)]
    several_goals_phrases: Annotated[list[str], Field(min_length=1)]
    # After the title, on every platform. {name} is the player's name, however long, and {mode} the kind of match.
    caption: Text
    # A name longer than this shows as name_stand_in in the titles.
    max_name_length: PositiveInt
    name_stand_in: Text

    @field_validator(*SHORT_PHRASE_PLACEHOLDERS)
    @classmethod
    def phrases_are_titles(cls, phrases: list[str], info: ValidationInfo) -> list[str]:
        for phrase in phrases:
            check_placeholders(phrase, SHORT_PHRASE_PLACEHOLDERS[info.field_name], {"name"})
            if phrase.count("{name}") > 1:
                raise ValueError(f"{{name}} appears more than once in {phrase!r}")
            without_angle_brackets(phrase)
            without_hashtags(phrase)
        return phrases

    @field_validator("caption")
    @classmethod
    def caption_fits_every_platform(cls, caption: str) -> str:
        check_placeholders(caption, {"name", "mode"})
        without_angle_brackets(caption)
        return without_hashtags(caption)

    @field_validator("name_stand_in")
    @classmethod
    def stand_in_is_plain_text(cls, stand_in: str) -> str:
        check_placeholders(stand_in, ())
        without_angle_brackets(stand_in)
        return without_hashtags(stand_in)

    @property
    def phrases(self) -> list[str]:
        """Every title phrase, of both lists."""
        return [*self.one_goal_phrases, *self.several_goals_phrases]


class KindSettings(Section):
    """What the texts say of the matches of one playlist: the kind of match, which the settings' texts give as {mode},
    the words that would be false of it, and the hashtags of its shorts."""

    mode: Text
    banned_words: list[Text]
    youtube_hashtags: Annotated[list[str], Field(max_length=MAX_SHORT_HASHTAGS)]
    instagram_hashtags: Annotated[list[str], Field(max_length=MAX_SHORT_HASHTAGS)]
    tiktok_hashtags: Annotated[list[str], Field(max_length=MAX_SHORT_HASHTAGS)]

    @field_validator("mode")
    @classmethod
    def mode_is_plain_text(cls, mode: str) -> str:
        check_placeholders(mode, ())
        without_angle_brackets(mode)
        return without_hashtags(mode)

    @field_validator("youtube_hashtags", "instagram_hashtags", "tiktok_hashtags")
    @classmethod
    def hashtags_are_hashtags(cls, hashtags: list[str]) -> list[str]:
        return check_hashtags(hashtags)

    @model_validator(mode="after")
    def true_of_its_matches(self) -> Self:
        texts = [self.mode, *self.youtube_hashtags, *self.instagram_hashtags, *self.tiktok_hashtags]
        if banned := sorted({word for text in texts for word in words_in(text, self.banned_words)}):
            raise ValueError(f"the mode and the hashtags have words of its banned_words: {', '.join(banned)}")
        return self

    @property
    def hashtags(self) -> list[str]:
        return [*self.youtube_hashtags, *self.instagram_hashtags, *self.tiktok_hashtags]


class StandoutStats(Section):
    """How much of a stat, in one match, is worth a title."""

    goals: PositiveInt
    saves: PositiveInt
    flip_resets: PositiveInt


# The facts a title can say, as the lists of TitlePhrases, with the placeholders each list may use and those it must:
# the player's name, and what says its fact.
TITLE_PLACEHOLDERS = {
    "hooks": ({"name", "mode"}, {"name"}),
    "rival": ({"name", "rival", "mode", "matches"}, {"name", "rival"}),
    "teammate": ({"name", "teammate", "mode", "matches"}, {"name", "teammate"}),
    "goals": ({"name", "goals", "mode", "matches"}, {"name", "goals"}),
    "saves": ({"name", "saves", "mode", "matches"}, {"name", "saves"}),
    "flip_resets": ({"name", "flip_resets", "mode", "matches"}, {"name", "flip_resets"}),
    "overtime": ({"name", "mode", "matches"}, {"name"}),
    "format": ({"name", "mode", "matches"}, {"name", "mode"}),
}
# The facts of one match's stat, whose title says it was in one match.
STAT_FACTS = ("goals", "saves", "flip_resets")
# The most words before the player's name in a title that says a fact, so that phones don't cut the name off.
MAX_WORDS_BEFORE_NAME = 2
DIGIT = re.compile(r"\d")


def words_before_name(title: str) -> int:
    """How many words come before {name} in `title`."""
    return len(title.split("{name}", 1)[0].split())


def check_title(title: str, fact: str) -> str:
    """`title`, if it can be a title of `fact`, one of TITLE_PLACEHOLDERS: with only the placeholders it may have, those
    it must, {name} once and near the start unless it is a hook, no number of its own, no < or >, and room for any name.
    Raises ValueError otherwise."""
    allowed, required = TITLE_PLACEHOLDERS[fact]
    check_placeholders(title, allowed, required)
    if title.count("{name}") > 1:
        raise ValueError(f"{{name}} appears more than once in {title!r}")
    without_angle_brackets(title)
    if DIGIT.search(PLACEHOLDER.sub("", title)):
        raise ValueError(f"{title!r} has a number: a title's numbers come only from its placeholders")
    if fact != "hooks" and words_before_name(title) > MAX_WORDS_BEFORE_NAME:
        raise ValueError(f"{title!r} has more than {MAX_WORDS_BEFORE_NAME} words before {{name}}")
    if len(PLACEHOLDER.sub("X", title)) > MAX_TITLE_LENGTH:
        raise ValueError(f"{title!r} is longer than YouTube's {MAX_TITLE_LENGTH} characters with any name")
    return title


class TitlePhrases(Section):
    """The settings' titles of one tone: hooks, which need no fact, and for each fact a title can say, titles that say
    it. Each has {name} exactly once and no number: its numbers come from its placeholders."""

    hooks: Annotated[list[str], Field(min_length=1)]
    rival: Annotated[list[str], Field(min_length=1)]
    teammate: Annotated[list[str], Field(min_length=1)]
    goals: Annotated[list[str], Field(min_length=1)]
    saves: Annotated[list[str], Field(min_length=1)]
    flip_resets: Annotated[list[str], Field(min_length=1)]
    overtime: Annotated[list[str], Field(min_length=1)]
    format: Annotated[list[str], Field(min_length=1)]

    @field_validator(*TITLE_PLACEHOLDERS)
    @classmethod
    def phrases_are_titles(cls, phrases: list[str], info: ValidationInfo) -> list[str]:
        return [check_title(phrase, info.field_name) for phrase in phrases]

    @property
    def phrases(self) -> list[str]:
        """Every title, of every list."""
        return [phrase for name in TITLE_PLACEHOLDERS for phrase in getattr(self, name)]


class FactWords(Section):
    """How a text says a fact, as whole words in any case: that a listed player is a rival or a teammate, that a stat is
    of one match, and that the match went to overtime."""

    rival: Annotated[list[Text], Field(min_length=1)]
    teammate: Annotated[list[Text], Field(min_length=1)]
    one_match: Annotated[list[Text], Field(min_length=1)]
    overtime: Annotated[list[Text], Field(min_length=1)]

    @model_validator(mode="after")
    def rivals_are_not_teammates(self) -> Self:
        rival = {word.casefold() for word in self.rival}
        if both := sorted({word for word in self.teammate if word.casefold() in rival}):
            raise ValueError(f"words are both rival and teammate: {', '.join(both)}")
        return self

    def problem(self, fact: str, text: str) -> str | None:
        """What is wrong with how `text` says `fact`, one of TITLE_PLACEHOLDERS, or None if nothing. Its placeholders
        don't count: {rival} doesn't say that someone is a rival. Only a title of overtime says it."""
        text = PLACEHOLDER.sub(" ", text)
        if fact != "overtime" and (said := words_in(text, self.overtime)):
            return f"it says the match went to overtime ({', '.join(said)}), which only an overtime title can"
        if fact in ("rival", "teammate"):
            other = "teammate" if fact == "rival" else "rival"
            if not words_in(text, getattr(self, fact)):
                return f"it doesn't say that {{{fact}}} is a {fact}, with a word of words.{fact}"
            if wrong := words_in(text, getattr(self, other)):
                return f"it calls {{{fact}}} a {other}: {', '.join(wrong)}"
        if fact in STAT_FACTS and not words_in(text, self.one_match):
            return "it doesn't say that the stat is of one match, with a word of words.one_match"
        if fact == "overtime" and not words_in(text, self.overtime):
            return "it doesn't say that the match went to overtime, with a word of words.overtime"
        return None


# What the texts of a top may say: how many goals it has, and its number in the series.
TOP_PLACEHOLDERS = {"goals", "number"}
# What the line of each of its goals may say, and must.
GOAL_LINE_PLACEHOLDERS = {"start", "place", "scorer"}
# Between the goals that share a chapter.
GOAL_SEPARATOR = " + "
# A time in a text, such as 0:30, which YouTube could take for a chapter.
TIME = re.compile(r"\d:\d\d")
# The highest number of the series a top's title is checked for.
LARGEST_TOP_NUMBER = 9999


def without_times(text: str) -> str:
    """`text`, if it has no time of its own, such as 0:30: in a top's description, YouTube could take it for the start
    of a chapter. Raises ValueError otherwise."""
    if TIME.search(PLACEHOLDER.sub("0", text)):
        raise ValueError(f"{text!r} has a time, which YouTube could take for a chapter")
    return text


class TopMetadataSettings(Section):
    """The title, the description and the thumbnail of the "Top 20 goals" videos."""

    title: Text
    # The description: the intro, a line per goal in the order they play, and the call to subscribe.
    intro: Text
    goal_line: Text
    call: Text
    # The thumbnail's texts, from the biggest.
    thumbnail_top: Text
    thumbnail_title: Text
    thumbnail_number: Text
    # How long before the goal the thumbnail's frame is, in seconds of the video of its replay, which is slow there.
    thumbnail_seconds_before: Annotated[float, Field(gt=0, le=5)]

    @field_validator("title", "thumbnail_number")
    @classmethod
    def say_the_number(cls, text: str) -> str:
        return without_angle_brackets(check_placeholders(text, TOP_PLACEHOLDERS, {"number"}))

    @field_validator("intro", "call", "thumbnail_top", "thumbnail_title")
    @classmethod
    def top_placeholders(cls, text: str) -> str:
        return without_angle_brackets(check_placeholders(text, TOP_PLACEHOLDERS))

    @field_validator("intro", "call")
    @classmethod
    def only_goals_have_times(cls, text: str) -> str:
        return without_times(text)

    @field_validator("goal_line")
    @classmethod
    def goal_line_is_a_chapter(cls, line: str) -> str:
        check_placeholders(line, GOAL_LINE_PLACEHOLDERS, GOAL_LINE_PLACEHOLDERS)
        if "\n" in line or not line.startswith("{start} "):
            raise ValueError(f"{line!r} must be one line that starts with {{start}} and a space, as YouTube's chapters "
                             "do")
        return without_times(without_angle_brackets(line))

    def filled_title(self, number: int, goals: int) -> str:
        return fill(self.title, number=number, goals=goals)

    def description(self, number: int, chapters: Sequence[tuple[str, Sequence[tuple[int, str]]]]) -> str:
        """The description of the top `number`, with a line for each of `chapters`, in the order they play: when it
        starts, as the text shows it, and the place and the scorer of each of its goals."""
        goal_text = self.goal_line.removeprefix("{start} ")
        lines = "\n".join(
            f"{start} " + GOAL_SEPARATOR.join(fill(goal_text, place=place, scorer=scorer) for place, scorer in goals)
            for start, goals in chapters)
        count = sum(len(goals) for _, goals in chapters)
        intro, call = (fill(text, number=number, goals=count) for text in (self.intro, self.call))
        return paragraphs(intro, lines, call)

    def problems(self, goals: int) -> list[str]:
        """Which of the texts of a top of `goals` goals would be over YouTube's limits, with the longest names."""
        problems = []
        if len(self.filled_title(LARGEST_TOP_NUMBER, goals)) > MAX_TITLE_LENGTH:
            problems.append(f"title would be longer than YouTube's {MAX_TITLE_LENGTH} characters with the number "
                            f"{LARGEST_TOP_NUMBER}")
        # A character takes up to 4 bytes, and goals that share a chapter take less than on lines of their own.
        longest = [("0:00:00", [(place, "\N{ROCKET}" * LONGEST_PLAYER_NAME)])
                   for place in range(goals, 0, -1)]
        if len(self.description(LARGEST_TOP_NUMBER, longest).encode()) > MAX_DESCRIPTION_BYTES:
            problems.append(f"the description of {goals} goals would be longer than YouTube's "
                            f"{MAX_DESCRIPTION_BYTES} bytes with names of {LONGEST_PLAYER_NAME} characters")
        return problems


# What each line of a description's list of matches may say, and what it must.
MATCH_LINE_PLACEHOLDERS = {"start", "number", "team", "opponents", "month", "year"}
MATCH_LINE_REQUIRED = {"start", "team", "opponents", "month", "year"}


class MetadataSettings(Section):
    # The titles of a video whose player won its first match, their best one, and of one whose matches they all lost
    # or drew.
    titles: TitlePhrases
    bad_titles: TitlePhrases
    # After every title that still fits in YouTube's 100 characters.
    title_ending: str
    # A video gets a title that says a fact of it 1 time in this many, at random. The others get a hook.
    fact_title_one_in: PositiveInt
    # The description's text for the viewer, with the call to follow, in whose style the LLM writes its own, and which
    # is used when it can't. Then come the video's matches.
    learning: Text
    matches_heading: Text
    match_line: Text
    months: Annotated[list[Text], Field(min_length=12, max_length=12)]
    # The SSL badge's file name, in the assets folder.
    badge: Annotated[str, Field(pattern=r"^[^/\\]+$")]
    thumbnail_width: Annotated[int, Field(ge=640, le=1280)]
    thumbnail_height: Annotated[int, Field(ge=360, le=720)]
    # At 1.43 or more, the thumbnail's frame, centred across, leaves out the boost meter on the right 15% of the frame.
    zoom: Annotated[float, Field(ge=1.43, le=3)]
    standout: StandoutStats
    words: FactWords
    # What is true of the matches of each playlist.
    ranked: KindSettings
    private: KindSettings
    llm: LlmSettings
    moment: MomentRules
    shorts: ShortsMetadataSettings
    top: TopMetadataSettings

    @field_validator("title_ending")
    @classmethod
    def ending_fits(cls, ending: str) -> str:
        check_placeholders(ending, ())
        without_angle_brackets(ending)
        if len(ending) >= MAX_TITLE_LENGTH:
            raise ValueError(f"the ending leaves no room for a title in YouTube's {MAX_TITLE_LENGTH} characters")
        return ending

    @field_validator("learning")
    @classmethod
    def learning_fits(cls, learning: str) -> str:
        check_placeholders(learning, {"name", "mode"})
        without_angle_brackets(learning)
        if len(learning.encode()) > MAX_DESCRIPTION_BYTES:
            raise ValueError(f"the learning text is longer than YouTube's {MAX_DESCRIPTION_BYTES} bytes")
        return learning

    @field_validator("matches_heading")
    @classmethod
    def heading_is_plain_text(cls, heading: str) -> str:
        check_placeholders(heading, ())
        return without_angle_brackets(heading)

    @field_validator("match_line")
    @classmethod
    def match_line_placeholders(cls, line: str) -> str:
        check_placeholders(line, MATCH_LINE_PLACEHOLDERS, MATCH_LINE_REQUIRED)
        if "\n" in line:
            raise ValueError(f"{line!r} must be one line")
        return without_angle_brackets(line)

    @field_validator("months")
    @classmethod
    def months_are_plain_text(cls, months: list[str]) -> list[str]:
        return [without_angle_brackets(check_placeholders(month, ())) for month in months]

    @field_validator("badge")
    @classmethod
    def badge_is_a_file_name(cls, badge: str) -> str:
        if badge in {".", ".."}:
            raise ValueError(f"{badge!r} is not a file name")
        return badge

    @model_validator(mode="after")
    def thumbnail_is_16_by_9(self) -> Self:
        check_16_by_9(self.thumbnail_width, self.thumbnail_height, "The thumbnail size")
        return self

    @model_validator(mode="after")
    def fact_titles_say_their_fact(self) -> Self:
        problems = [f"{tone}.{fact}: {phrase!r}: {problem}"
                    for tone, phrases in (("titles", self.titles), ("bad_titles", self.bad_titles))
                    for fact in TITLE_PLACEHOLDERS for phrase in getattr(phrases, fact)
                    if (problem := self.words.problem(fact, phrase))]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def texts_are_true_of_every_kind(self) -> Self:
        """The texts the settings share between playlists say nothing false of either: what only one kind can say comes
        from {mode}. Nothing says what llm.banned_words bans."""
        banned = [*self.llm.banned_words, *(word for kind in self.kinds.values() for word in kind.banned_words)]
        shared = [*self.titles.phrases, *self.bad_titles.phrases, self.title_ending, self.learning,
                  self.matches_heading, self.match_line, *self.shorts.phrases, self.shorts.caption,
                  self.shorts.name_stand_in]
        if found := sorted({word for text in shared for word in words_in(text, banned)}):
            raise ValueError(f"the titles, the learning text, the match list and the shorts' text are for every "
                             f"playlist, and have words that are banned for one: {', '.join(found)}. Use {{mode}} for "
                             f"what is true of only one")
        kind_texts = [text for kind in self.kinds.values() for text in (kind.mode, *kind.hashtags)]
        if found := sorted({word for text in kind_texts for word in words_in(text, self.llm.banned_words)}):
            raise ValueError(f"the modes and hashtags have words of llm.banned_words: {', '.join(found)}")
        return self

    @model_validator(mode="after")
    def short_texts_fit(self) -> Self:
        """Every short title fits YouTube's limit with the longest name a title shows and the longest mode, and the
        longest title with the caption and each kind's hashtags fits each platform's."""
        shorts = self.shorts
        mode = max((kind.mode for kind in self.kinds.values()), key=len)
        name = "x" * max(shorts.max_name_length, len(shorts.name_stand_in))
        titles = {phrase: fill(phrase, name=name, goals=LARGEST_SHORT_COUNT, mode=mode) for phrase in shorts.phrases}
        if too_long := [phrase for phrase, title in titles.items() if len(title) > MAX_TITLE_LENGTH]:
            raise ValueError(f"the shorts' {', '.join(map(repr, too_long))} would be longer than YouTube's "
                             f"{MAX_TITLE_LENGTH} characters with a name of {len(name)} characters")
        caption = fill(shorts.caption, name="x" * LONGEST_PLAYER_NAME, mode=mode)
        longest = max(titles.values(), key=utf16_length)
        problems = []
        for playlist, kind in self.kinds.items():
            problems += [
                f"the {platform} caption of a {playlist} short would be longer than {MAX_CAPTION_LENGTH} characters "
                "with the longest title"
                for platform, hashtags in (("instagram", kind.instagram_hashtags), ("tiktok", kind.tiktok_hashtags))
                if utf16_length(short_caption(longest, caption, hashtags)) > MAX_CAPTION_LENGTH
            ]
            if len(short_description(caption, kind.youtube_hashtags).encode()) > MAX_DESCRIPTION_BYTES:
                problems.append(f"the YouTube description of a {playlist} short would be longer than YouTube's "
                                f"{MAX_DESCRIPTION_BYTES} bytes")
        if problems:
            raise ValueError(f"{'; '.join(problems)}, and a name of {LONGEST_PLAYER_NAME} characters")
        return self

    @property
    def kinds(self) -> dict[str, KindSettings]:
        """What is true of the matches of each playlist, by the playlist."""
        return {RANKED_PLAYLIST: self.ranked, PRIVATE_PLAYLIST: self.private}


def _times(slots: list[str]) -> tuple[time, ...]:
    return tuple(sorted(time.fromisoformat(slot) for slot in slots))


class UploaderSettings(Section):
    timezone: Text
    slots: Annotated[list[str], Field(min_length=1)]
    min_lead_minutes: NonNegativeInt
    category_id: Annotated[str, Field(pattern=r"^\d+$")]
    made_for_kids: bool
    contains_synthetic_media: bool
    paid_product_placement: bool
    license: Literal["youtube", "creativeCommon"]
    embeddable: bool
    notify_subscribers: bool
    upload_retries: NonNegativeInt
    thumbnail_tries: PositiveInt
    thumbnail_retry_seconds: NonNegativeInt
    # The videos and shorts uploaded in any 24 hours, together: YouTube refuses more from the channel.
    max_uploads_in_24_hours: PositiveInt
    # The shorts' own publish times and notifications. The rest above is the same for both.
    shorts_slots: Annotated[list[str], Field(min_length=1)]
    shorts_notify_subscribers: bool

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, zone: str) -> str:
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown time zone {zone!r}. Use an IANA name such as America/Bogota") from None
        return zone

    @field_validator("slots", "shorts_slots")
    @classmethod
    def valid_slots(cls, slots: list[str]) -> list[str]:
        for slot in slots:
            if not re.fullmatch(r"\d{2}:\d{2}", slot):
                raise ValueError(f"invalid slot {slot!r}. Use 24-hour times such as 12:00")
            try:
                time.fromisoformat(slot)
            except ValueError:
                raise ValueError(f"invalid slot {slot!r}. Use 24-hour times such as 12:00") from None
        if repeated := sorted({slot for slot in slots if slots.count(slot) > 1}):
            raise ValueError(f"slots appear more than once: {', '.join(repeated)}")
        return slots

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def slot_times(self) -> tuple[time, ...]:
        """The videos' slots as times of day, earliest first."""
        return _times(self.slots)

    @property
    def shorts_slot_times(self) -> tuple[time, ...]:
        """The shorts' slots as times of day, earliest first."""
        return _times(self.shorts_slots)

    @property
    def lead(self) -> timedelta:
        return timedelta(minutes=self.min_lead_minutes)


class JobSettings(Section):
    """The sections one job reads, which the orchestrator passes it as JSON in the variable named `ENV`."""

    ENV: ClassVar[str]

    @classmethod
    def from_env(cls) -> Self:
        """The job's settings from the environment. Exits with JobExit.SETUP, listing every problem, if they are
        missing or invalid."""
        value = os.getenv(cls.ENV, "").strip()
        if not value:
            exit_job(JobExit.SETUP, f"{cls.ENV} is not set. {ORCHESTRATOR_HINT}")
        try:
            return cls.model_validate_json(value)
        except ValidationError as error:
            exit_job(JobExit.SETUP, f"{cls.ENV} is invalid: {'; '.join(describe_errors(error))}. {ORCHESTRATOR_HINT}")


class ScraperJobSettings(JobSettings):
    ENV = "SCRAPER_SETTINGS"
    scraper: ScraperSettings


class RendererJobSettings(JobSettings):
    ENV = "RENDERER_SETTINGS"
    # For the tops: the players it lists, the most popular first.
    scraper: ScraperSettings
    renderer: RendererSettings
    top: TopSettings


class EditorJobSettings(JobSettings):
    ENV = "EDITOR_SETTINGS"
    channel: ChannelSettings
    # For the names it lists.
    scraper: ScraperSettings
    editor: EditorSettings
    shorts: ShortsSettings


class MetadataJobSettings(JobSettings):
    ENV = "METADATA_SETTINGS"
    channel: ChannelSettings
    # For the names it lists.
    scraper: ScraperSettings
    metadata: MetadataSettings
    shorts: ShortsSettings


class UploaderJobSettings(JobSettings):
    ENV = "UPLOADER_SETTINGS"
    channel: ChannelSettings
    uploader: UploaderSettings
    shorts: ShortsSettings


# Every job that reads settings, in the order of the pipeline.
JOB_SETTINGS: tuple[type[JobSettings], ...] = (
    ScraperJobSettings, RendererJobSettings, EditorJobSettings, MetadataJobSettings, UploaderJobSettings,
)
