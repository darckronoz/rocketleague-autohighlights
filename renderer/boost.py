"""Turn the AutoHighlights plugin's boost log into the boost timeline the editor draws its HUD from."""

from collections.abc import Sequence

from autohighlights_common.highlights import ReplayPlayer

from errors import ReplayFailed
from video_log import read_log, video_csv

# The timeline is saved next to the render as <ballchasing_id><BOOST_SUFFIX>.
BOOST_SUFFIX = ".boost.csv"


def video_boost_csv(log: str, players: Sequence[ReplayPlayer], stopped_at: float) -> str:
    """The plugin's boost log timed on the video, with one column per player in the order of `players`, which is the
    order the DB stores in replay_players. The header names the players.

    The log is in unix time. Its times are written counted back from `stopped_at`, the unix time OBS was asked to stop
    recording: the video ends on that moment.
    """
    header, samples = read_log(log)
    keys = header[1:]
    columns = []
    for player in players:
        if player.key not in keys:
            raise ReplayFailed(f"The boost log has no column for {player.describe()}. Its players: {', '.join(keys)}.")
        columns.append(keys.index(player.key) + 1)
    return video_csv([player.name for player in players], columns, samples, stopped_at)
