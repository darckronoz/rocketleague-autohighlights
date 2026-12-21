"""The goals of each rendered match, which the renderer gets from the game, and the shorts made of them."""

from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Self

from autohighlights_common.matches import JsonbEntry


class ScorerMatch(StrEnum):
    """How a goal's scorer, as the replay lists them by name and team, was found among the replay's players."""

    RESOLVED = "resolved"
    # Several players of the scorer's team have that name.
    AMBIGUOUS = "ambiguous"
    NOT_FOUND = "not_found"
    # The goal's team has more goals listed than it scored, as an own goal may be: which of them is the own goal can't
    # be told, so none is credited.
    UNCERTAIN_TEAM = "uncertain_team"


class FrameTimeStatus(StrEnum):
    """Whether a replay frame, such as a goal's, could be timed on the video."""

    OK = "ok"
    # Not in the video: shown before the recording started or after it stopped, or never shown.
    OUTSIDE_SPAN = "outside_span"
    # In the video, but when exactly can't be told.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ReplayPlayer(JsonbEntry):
    """A player of the loaded replay, as the AutoHighlights plugin reports them. `key` is the replay's own ID for them,
    `uid` their SteamID and `epic_id` their Epic account ID, each empty when they have none."""

    key: str
    name: str
    team: str
    platform: str
    uid: str
    epic_id: str

    @classmethod
    def from_status(cls, data: dict) -> Self:
        return cls(**{field.name: data[field.name] for field in fields(cls)})

    def describe(self) -> str:
        return f"{self.name} ({self.key}, {self.team})"
