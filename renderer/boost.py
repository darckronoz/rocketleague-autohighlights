"""Turn the AutoHighlights plugin's boost log into the boost timeline the editor draws its HUD from."""

import csv
import io
from collections.abc import Sequence

from errors import ReplayFailed
from players import ReplayPlayer

# The timeline is saved next to the render as <ballchasing_id><BOOST_SUFFIX>.
BOOST_SUFFIX = ".boost.csv"


def video_boost_csv(log: str, players: Sequence[ReplayPlayer], video_offset: float) -> str:
    """The plugin's boost log with its times moved onto the video, and one column per player in the order of
    `players`, which is the order the DB stores in replay_players. The header names the players.

    The log's time starts when the replay was released, which is `video_offset` seconds into the video.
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
    writer.writerow(["seconds", *(player.name for player in players)])
    for sample in samples:
        writer.writerow([f"{float(sample[0]) + video_offset:.4f}", *(sample[column] for column in columns)])
    return timeline.getvalue()
