"""Find the player whose view to record among the players of the loaded replay."""

from collections.abc import Sequence

from autohighlights_common.highlights import ReplayPlayer
from autohighlights_common.matches import Account, MatchPlayer, PlayerStats, ProPlayer

from errors import ReplayRejected


def same_account(player: ReplayPlayer, account: Account) -> bool:
    """Whether `player` has the account ballchasing names as `account`: Steam players by their SteamID, Epic players
    by their Epic account ID, in any case."""
    platform, platform_id = account
    if not platform or not platform_id:
        return False
    return player.platform == platform and platform_id.lower() in (player.uid.lower(), player.epic_id.lower())


def find_player(pro: ProPlayer, players: Sequence[ReplayPlayer]) -> ReplayPlayer | None:
    """Find the pro by platform ID, or else by a unique exact name on the same team.

    The name is a last resort: ballchasing sometimes replaces special characters in names.
    """
    if by_account := next((player for player in players if same_account(player, pro.account)), None):
        return by_account
    same_name = [player for player in players if player.team == pro.team and player.name == pro.name]
    return same_name[0] if len(same_name) == 1 else None


def require_player(pro: ProPlayer | None, players: Sequence[ReplayPlayer]) -> ReplayPlayer:
    """The video's player in the replay. Raises ReplayRejected if they are not in it."""
    player = find_player(pro, players) if pro else None
    if player is None:
        raise ReplayRejected(f"The video's player, {pro.describe() if pro else 'unknown'}, is not in the replay. "
                             f"Replay players: {', '.join(player.describe() for player in players) or 'none'}.")
    return player


def match_players(players: Sequence[ReplayPlayer], followed: ReplayPlayer,
                  stats: Sequence[PlayerStats]) -> tuple[MatchPlayer, ...]:
    """The replay's players as the DB stores them, in the game's order, with the followed player as the POV, and each
    with the account of the ballchasing `stats` that are theirs, or none if no stats are."""

    def entry(player: ReplayPlayer) -> MatchPlayer:
        platform, platform_id = next(((each.platform, each.platform_id) for each in stats
                                      if same_account(player, (each.platform, each.platform_id))), (None, None))
        return MatchPlayer(player.name, player.team, pov=player == followed, platform=platform,
                           platform_id=platform_id)

    return tuple(entry(player) for player in players)
