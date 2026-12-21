import csv
import io

import pytest

from autohighlights_common.highlights import ReplayPlayer

from boost import video_boost_csv
from errors import ReplayFailed

BLUE = ReplayPlayer("Steam|1|0", "Blue, Jr.", "blue", "steam", "1", "")
ORANGE = ReplayPlayer("Epic|abc|0", "Orange", "orange", "epic", "0", "abc")
LOG = (
    "unix_seconds,Epic|abc|0,Steam|1|0\n"
    "1700000000.0000,33,33\n"
    "1700000000.0042,30,33\n"
    "1700000001.5000,-1,100\n"
)
STOPPED_AT = 1700000001.25


def rows(timeline: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(timeline)))


def test_orders_the_columns_like_the_players_and_names_them():
    header, *samples = rows(video_boost_csv(LOG, [BLUE, ORANGE], STOPPED_AT))

    assert header == ["seconds_to_end", "Blue, Jr.", "Orange"]
    assert [sample[1:] for sample in samples] == [["33", "33"], ["33", "30"], ["100", "-1"]]


def test_counts_the_times_back_from_the_end_of_the_video():
    samples = rows(video_boost_csv(LOG, [BLUE, ORANGE], STOPPED_AT))[1:]

    assert [sample[0] for sample in samples] == ["-1.2500", "-1.2458", "0.2500"]


def test_fails_when_a_player_has_no_column():
    missing = ReplayPlayer("Steam|2|0", "Missing", "blue", "steam", "2", "")

    with pytest.raises(ReplayFailed, match="Missing"):
        video_boost_csv(LOG, [BLUE, missing], STOPPED_AT)
