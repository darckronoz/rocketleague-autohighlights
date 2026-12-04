"""Choose which pro player's view to record and find them among the players of the loaded replay."""

from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Self

from autohighlights_common.matches import MatchPlayer, ProPlayer

from errors import ReplayRejected


@dataclass(frozen=True)
class ReplayPlayer:
    """A player of the loaded replay, as the AutoHighlights plugin reports them."""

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


def rank_pros(pros: Sequence[ProPlayer]) -> list[ProPlayer]:
    """The pros in the order to try them: the MVP, then pros on the winning team, then the rest, keeping their order."""
    return sorted(pros, key=lambda pro: (not pro.mvp, not pro.on_winning_team))


def find_player(pro: ProPlayer, players: Sequence[ReplayPlayer]) -> ReplayPlayer | None:
    """Find the pro by platform ID, or else by a unique exact name on the same team.

    Steam players are identified by their SteamID and Epic players by their Epic account ID. The name is a
    last resort: ballchasing sometimes replaces special characters in names.
    """
    if pro.platform and pro.platform_id:
        wanted = pro.platform_id.lower()
        for player in players:
            if player.platform == pro.platform and wanted in (player.uid.lower(), player.epic_id.lower()):
                return player
    same_name = [player for player in players if player.team == pro.team and player.name == pro.name]
    return same_name[0] if len(same_name) == 1 else None


def choose_pro(pros: Sequence[ProPlayer], players: Sequence[ReplayPlayer]) -> tuple[ProPlayer, ReplayPlayer]:
    """The highest ranked pro who is in the replay, and their player in it."""
    for pro in rank_pros(pros):
        if player := find_player(pro, players):
            return pro, player
    raise ReplayRejected(
        f"None of the pro players is in the replay. Pros: {', '.join(pro.describe() for pro in pros) or 'none'}. "
        f"Replay players: {', '.join(player.describe() for player in players) or 'none'}."
    )


def match_players(players: Sequence[ReplayPlayer], followed: ReplayPlayer) -> tuple[MatchPlayer, ...]:
    """The replay's players as the DB stores them, in the game's order, with the followed player as the POV."""
    return tuple(MatchPlayer(player.name, player.team, pov=player == followed) for player in players)
