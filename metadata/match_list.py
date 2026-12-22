"""The list of a video's matches that ends its description: when each one starts in the video, its teams, with the
names the scraper's list gives the players, and when it was played. Never its score."""

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC

from autohighlights_common.matches import Account, MatchPlayer, pov_player, pov_shown_name, shown_name
from autohighlights_common.settings import MetadataSettings, fill
from autohighlights_common.videos import Video

from errors import MetadataFailed
from phrases import plain_name


def timestamp(seconds: float) -> str:
    """A time `seconds` into the video, as a description links it: rounded up, so that a click lands in its match."""
    minutes, seconds = divmod(math.ceil(round(seconds, 3)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def match_list(video: Video, starts: Sequence[float], listed_names: Mapping[Account, str],
               settings: MetadataSettings) -> str:
    """The heading and a line for each of the video's matches, in the order they play. `starts` are when each one
    starts, in seconds."""
    lines = [settings.matches_heading]
    for number, (match, start) in enumerate(zip(video.matches, starts, strict=True), 1):
        pov = pov_player(match.players)
        if pov is None:
            raise MetadataFailed(f"Match {number} has no POV player in replay_players, so its teams are unknown.")
        if match.played_at is None:
            raise MetadataFailed(f"Match {number} has no date in the DB.")

        def names(players: Iterable[MatchPlayer]) -> str:
            return ", ".join(plain_name(pov_shown_name(video.player, match.players, listed_names) if player.pov
                                        else shown_name(player.account, player.name, listed_names))
                             for player in players)

        team = [pov, *(player for player in match.players if player.team == pov.team and not player.pov)]
        played = match.played_at.astimezone(UTC)
        lines.append(fill(settings.match_line, start=timestamp(start), number=number, team=names(team),
                          opponents=names(player for player in match.players if player.team != pov.team),
                          month=settings.months[played.month - 1], year=played.year))
    return "\n".join(lines)
