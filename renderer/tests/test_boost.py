import csv
import io

import pytest

from boost import video_boost_csv
from errors import ReplayFailed
from players import ReplayPlayer

BLUE = ReplayPlayer("Steam|1|0", "Blue, Jr.", "blue", "steam", "1", "")
ORANGE = ReplayPlayer("Epic|abc|0", "Orange", "orange", "epic", "0", "abc")
LOG = (
    "seconds,Epic|abc|0,Steam|1|0\n"
    "0.0000,33,33\n"
    "0.0042,30,33\n"
    "1.5000,-1,100\n"
)


def rows(timeline: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(timeline)))


def test_orders_the_columns_like_the_players_and_names_them():
    header, *samples = rows(video_boost_csv(LOG, [BLUE, ORANGE], 0))

    assert header == ["seconds", "Blue, Jr.", "Orange"]
    assert [sample[1:] for sample in samples] == [["33", "33"], ["33", "30"], ["100", "-1"]]


def test_moves_the_times_onto_the_video():
    samples = rows(video_boost_csv(LOG, [BLUE, ORANGE], 2.25))[1:]

    assert [sample[0] for sample in samples] == ["2.2500", "2.2542", "3.7500"]


def test_fails_when_a_player_has_no_column():
    missing = ReplayPlayer("Steam|2|0", "Missing", "blue", "steam", "2", "")

    with pytest.raises(ReplayFailed, match="Missing"):
        video_boost_csv(LOG, [BLUE, missing], 0)
