"""Turn the AutoHighlights plugin's boost log into the boost timeline the editor draws its HUD from."""

import csv
import io
from collections.abc import Sequence

from errors import ReplayFailed
from players import ReplayPlayer

# The timeline is saved next to the render as <ballchasing_id><BOOST_SUFFIX>.
BOOST_SUFFIX = ".boost.csv"


def video_boost_csv(log: str, players: Sequence[ReplayPlayer], stopped_at: float) -> str:
    """The plugin's boost log timed on the video, with one column per player in the order of `players`, which is the
    order the DB stores in replay_players. The header names the players.

    The log is in unix time. Its times are written counted back from `stopped_at`, the unix time OBS was asked to stop
    recording: the video ends on that moment. Its start is not used, because OBS reports it late, by the encoder's delay.
    """
    header, *samples = csv.reader(io.StringIO(log))
    keys = header[1:]
    columns = []
    for player in players:
        if player.key not in keys:
            raise ReplayFailed(f"The boost log has no column for {player.describe()}. Its players: {', '.join(keys)}.")
        columns.append(keys.index(player.key) + 1)

    timeline = io.StringIO()
    writer = csv.writer(timeline, lineterminator="\n")
    writer.writerow(["seconds_to_end", *(player.name for player in players)])
    for sample in samples:
        writer.writerow([f"{float(sample[0]) - stopped_at:.4f}", *(sample[column] for column in columns)])
    return timeline.getvalue()
