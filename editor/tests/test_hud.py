"""The boost timeline and the HUD frames built from it, with small made-up row pictures."""

from fractions import Fraction

import pytest
from PIL import Image

from autohighlights_common.matches import MatchPlayer
from autohighlights_common.media import VideoInfo

from hud import BoostTimeline, frame_boosts, hud_stream, read_boost_timeline, without_short_gaps
from media import Box, EditFailed
from overlays import BOOST_VALUES, DEMOLISHED, HudSprites

# In replay_players order: the HUD shows the blue player first.
PLAYERS = (MatchPlayer("Orange, Jr.", "orange"), MatchPlayer("Blue", "blue"))
TIMELINE = BoostTimeline(seconds=(0.5, 1.0, 1.5), values=((33, 33), (20, 33), (DEMOLISHED, 100)))
ROW_SIZE = 2
VIDEO_SECONDS = 2.0
MIN_DEMOLISHED_SECONDS = 1.0


def write(tmp_path, text: str):
    path = tmp_path / "match.boost.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_reads_the_renderers_timeline_onto_the_video(tmp_path):
    path = write(tmp_path, 'seconds_to_end,"Orange, Jr.",Blue\n-1.5000,33,33\n-1.0000,20,33\n-0.5000,-1,100\n')

    assert read_boost_timeline(path, PLAYERS, VIDEO_SECONDS, MIN_DEMOLISHED_SECONDS) == TIMELINE


@pytest.mark.parametrize("text, problem", [
    (None, "not found"),
    ("", "no boost samples"),
    ('seconds_to_end,"Orange, Jr.",Blue\n', "no boost samples"),
    ("seconds_to_end,Someone,Blue\n-1.5,33,33\n", "not of the match's players"),
    ('seconds_to_end,"Orange, Jr.",Blue\n-1.5,33\n', "line 2"),
    ('seconds_to_end,"Orange, Jr.",Blue\n-1.5,33,101\n', "line 2"),
    ('seconds_to_end,"Orange, Jr.",Blue\n-1.5,33,33\nsoon,33,33\n', "line 3"),
])
def test_rejects_a_missing_or_broken_timeline(tmp_path, text, problem):
    path = tmp_path / "missing.boost.csv" if text is None else write(tmp_path, text)

    with pytest.raises(EditFailed, match=problem):
        read_boost_timeline(path, PLAYERS, VIDEO_SECONDS, MIN_DEMOLISHED_SECONDS)


def test_rejects_a_timeline_that_is_not_utf_8(tmp_path):
    path = tmp_path / "match.boost.csv"
    path.write_bytes(b"seconds_to_end,\xff\xfe\n-1.5,33,33\n")

    with pytest.raises(EditFailed, match="is not a UTF-8 CSV file"):
        read_boost_timeline(path, PLAYERS, VIDEO_SECONDS, MIN_DEMOLISHED_SECONDS)


SHORT_GAPS = BoostTimeline(
    seconds=(0.0, 0.05, 1.0, 1.05, 2.0, 3.5, 4.0),
    values=((-1, 10), (40, 10), (40, -1), (35, 10), (35, -1), (35, 33), (35, -1)),
)


def test_short_moments_out_of_play_keep_the_boost_and_demolitions_stay():
    assert without_short_gaps(SHORT_GAPS, MIN_DEMOLISHED_SECONDS).values == (
        (40, 10), (40, 10), (40, 10), (35, 10), (35, -1), (35, 33), (35, -1),
    )


def test_a_moment_out_of_play_counts_as_a_demolition_from_the_time_the_settings_give():
    assert without_short_gaps(SHORT_GAPS, 0.05) == SHORT_GAPS
    assert without_short_gaps(SHORT_GAPS, 2.0).values[4] == (35, 10)


def test_each_frame_holds_the_last_sample_and_the_first_one_holds_before_it():
    boosts = list(frame_boosts(TIMELINE, Fraction(4), 8))

    assert boosts == [(33, 33)] * 4 + [(20, 33)] * 2 + [(DEMOLISHED, 100)] * 2


def sprites() -> HudSprites:
    """Two rows side by side, each ROW_SIZE square, after one transparent column. A row's picture is coloured
    (value + 1, row), so a frame tells which pictures it shows."""
    row_boxes = (Box(1, 0, ROW_SIZE, ROW_SIZE), Box(1 + ROW_SIZE, 0, ROW_SIZE, ROW_SIZE))
    rows = {
        value: tuple(Image.new("RGBA", (ROW_SIZE, ROW_SIZE), (value + 1, row, 0, 255)) for row in range(2))
        for value in BOOST_VALUES
    }
    return HudSprites(Box(10, 20, 1 + 2 * ROW_SIZE, ROW_SIZE), Image.new("RGBA", (1 + 2 * ROW_SIZE, ROW_SIZE)), row_boxes, rows)


def shown(frame: bytes) -> list[tuple[int, int]]:
    """The (value, row) each row's top-left pixel of `frame` shows, left to right."""
    width = 1 + 2 * ROW_SIZE
    image = Image.frombytes("RGBA", (width, ROW_SIZE), frame)
    return [(image.getpixel((x, 0))[0] - 1, image.getpixel((x, 0))[1]) for x in (1, 1 + ROW_SIZE)]


def test_hud_frames_show_each_player_in_display_order():
    video = VideoInfo(seconds=2, fps=Fraction(4), width=320, height=180)

    stream = hud_stream(sprites(), TIMELINE, PLAYERS, video)
    frames = list(stream.frames)

    assert stream.box == Box(10, 20, 1 + 2 * ROW_SIZE, ROW_SIZE)
    assert len(frames) == 8
    assert all(len(frame) == (1 + 2 * ROW_SIZE) * ROW_SIZE * 4 for frame in frames)
    # Blue (the second player) is the first row.
    assert shown(frames[0]) == [(33, 0), (33, 1)]
    assert shown(frames[4]) == [(33, 0), (20, 1)]
    assert shown(frames[7]) == [(100, 0), (DEMOLISHED, 1)]
    assert Image.frombytes("RGBA", (1 + 2 * ROW_SIZE, ROW_SIZE), frames[7]).getpixel((0, 0)) == (0, 0, 0, 0)
