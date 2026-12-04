"""The overlay pages drawn with headless Chromium. Needs Playwright's Chromium (`playwright install chromium`) and
ffmpeg on the PATH."""

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from autohighlights_common.matches import MatchPlayer
from autohighlights_common.media import VideoInfo

from media import FRAME_NAME
from overlays import BOOST_VALUES, DEMOLISHED, OverlayRenderer, display_order, page_query

# Small and at 30 fps, to keep the tests quick. The pages scale to any 16:9 size.
VIDEO = VideoInfo(seconds=60, fps=Fraction(30), width=320, height=180)
# The renders' size, where a CSS pixel is 4/3 of a video pixel.
RENDER = VideoInfo(seconds=60, fps=Fraction(60), width=2560, height=1440)
KICKOFF_BOOST = 33
GOLD = (255, 225, 77)
INTRO_SECONDS = 4.5
OUTRO_SECONDS = 5
PLAYERS = (
    MatchPlayer("Atow", "orange", pov=True),
    MatchPlayer("TempoH", "blue"),
    MatchPlayer("Joyo", "blue"),
    MatchPlayer("Arsenal✟", "orange"),
)


def alpha(frame: Path) -> bytes:
    """The frame's alpha channel, one byte per pixel."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(frame), "-vf", "alphaextract", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        check=True, capture_output=True,
    ).stdout


def size(frame: Path) -> tuple[int, int]:
    output = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(frame)],
        check=True, capture_output=True, text=True,
    ).stdout
    width, height = output.strip().split(",")
    return int(width), int(height)


@pytest.fixture(scope="module")
def renderer():
    with OverlayRenderer() as renderer:
        yield renderer


@pytest.fixture(scope="module")
def intro(renderer, tmp_path_factory):
    return renderer.render("intro", page_query(PLAYERS), VIDEO, tmp_path_factory.mktemp("intro"))


@pytest.fixture(scope="module")
def outro(renderer, tmp_path_factory):
    return renderer.render("outro", [], VIDEO, tmp_path_factory.mktemp("outro"))


@pytest.fixture(scope="module")
def hud(renderer):
    return renderer.render_hud(page_query(PLAYERS), RENDER)


def frames(overlay) -> list[Path]:
    return sorted(overlay.folder.glob("*.png"))


def test_page_query_lists_blue_then_orange_in_game_order_then_the_pov():
    assert page_query(PLAYERS) == [
        ("blue", "TempoH"), ("blue", "Joyo"), ("orange", "Atow"), ("orange", "Arsenal✟"), ("pov", "Atow"),
    ]


def test_display_order_is_blue_then_orange_in_game_order():
    assert display_order(PLAYERS) == [1, 2, 0, 3]


def test_page_query_without_a_pov():
    assert page_query([MatchPlayer("TempoH", "blue")]) == [("blue", "TempoH")]


@pytest.mark.parametrize("name, seconds", [("intro", INTRO_SECONDS), ("outro", OUTRO_SECONDS)])
def test_draws_one_frame_per_video_frame_at_the_video_size(request, name, seconds):
    overlay = request.getfixturevalue(name)

    assert overlay.seconds == seconds
    assert len(frames(overlay)) == seconds * VIDEO.fps
    assert frames(overlay)[0].name == FRAME_NAME % 0
    assert size(frames(overlay)[-1]) == (VIDEO.width, VIDEO.height)


def test_intro_leaves_the_kickoff_clear_before_and_after_it(intro):
    assert max(alpha(frames(intro)[0])) == 0
    assert max(alpha(frames(intro)[-1])) == 0


def test_intro_shows_the_names_in_the_middle(intro):
    assert max(alpha(frames(intro)[int(2 * VIDEO.fps)])) == 255


def test_outro_dims_the_whole_held_frame(outro):
    assert min(alpha(frames(outro)[-1])) > 128


def test_hud_sits_beside_the_scoreboard_on_even_pixels(hud):
    box = hud.box

    assert 0 < box.y < 40 and box.y + box.height < RENDER.height / 4
    assert box.x + box.width / 2 == pytest.approx(RENDER.width / 2, abs=2)
    assert all(value % 2 == 0 for value in (box.x, box.y, box.width, box.height))
    assert hud.base.size == (box.width, box.height)


def test_hud_has_one_row_per_player_blue_on_the_left(hud):
    middle = hud.box.width / 2

    assert len(hud.row_boxes) == len(PLAYERS)
    assert all(row.x + row.width < middle for row in hud.row_boxes[:2])
    assert all(row.x > middle for row in hud.row_boxes[2:])
    for first, second in zip(hud.row_boxes, hud.row_boxes[1:]):
        assert first.y + first.height <= second.y or first.x + first.width <= second.x


def test_hud_draws_every_row_at_every_value(hud):
    assert tuple(hud.rows) == BOOST_VALUES
    for images in hud.rows.values():
        assert [image.size for image in images] == [(row.width, row.height) for row in hud.row_boxes]


def test_hud_rows_change_with_the_value(hud):
    for row in range(len(PLAYERS)):
        pictures = [hud.rows[value][row].tobytes() for value in (DEMOLISHED, 0, 50, 100)]
        assert len(set(pictures)) == len(pictures)


def test_hud_rows_fit_the_plates_they_were_cut_from(hud):
    """A row pasted at its box over the base gives the page as Chromium drew it."""
    for row, box in enumerate(hud.row_boxes):
        cut = hud.base.crop((box.x, box.y, box.x + box.width, box.y + box.height))
        assert cut.tobytes() == hud.rows[KICKOFF_BOOST][row].tobytes()


def test_hud_draws_only_the_povs_row_in_gold(hud):
    pov_row = display_order(PLAYERS).index(next(index for index, player in enumerate(PLAYERS) if player.pov))

    gold_rows = [row for row, image in enumerate(hud.rows[KICKOFF_BOOST]) if GOLD + (255,) in image.get_flattened_data()]

    assert gold_rows == [pov_row]
