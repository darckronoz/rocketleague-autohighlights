"""The overlay pages drawn with headless Chromium. Needs Playwright's Chromium (`playwright install chromium`) and
ffmpeg on the PATH."""

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from autohighlights_common.matches import MatchPlayer

from media import FRAME_NAME, VideoInfo
from overlays import OverlayRenderer, intro_query

# Small and at 30 fps, to keep the tests quick. The pages scale to any 16:9 size.
VIDEO = VideoInfo(seconds=60, fps=Fraction(30), width=320, height=180)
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
    return renderer.render("intro", intro_query(PLAYERS), VIDEO, tmp_path_factory.mktemp("intro"))


@pytest.fixture(scope="module")
def outro(renderer, tmp_path_factory):
    return renderer.render("outro", [], VIDEO, tmp_path_factory.mktemp("outro"))


def frames(overlay) -> list[Path]:
    return sorted(overlay.folder.glob("*.png"))


def test_intro_query_lists_blue_then_orange_in_game_order_then_the_pov():
    assert intro_query(PLAYERS) == [
        ("blue", "TempoH"), ("blue", "Joyo"), ("orange", "Atow"), ("orange", "Arsenal✟"), ("pov", "Atow"),
    ]


def test_intro_query_without_a_pov():
    assert intro_query([MatchPlayer("TempoH", "blue")]) == [("blue", "TempoH")]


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
