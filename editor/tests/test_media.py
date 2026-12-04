"""add_intro_and_outro on short generated videos and overlays. Needs ffmpeg and ffprobe on the PATH."""

import re
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from media import FRAME_NAME, EditFailed, Overlay, add_intro_and_outro, probe

SIZE = "320x180"
FPS = 60
SOURCE_SECONDS = 2
INTRO_SECONDS = 0.5
OUTRO_SECONDS = 1


def ffmpeg(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *args], check=True, capture_output=True, text=True)


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    """A video like a render: H.264 with a moving picture and a steady tone for the game sound."""
    path = tmp_path_factory.mktemp("renders") / "render.mp4"
    ffmpeg(
        "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate={FPS}:duration={SOURCE_SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={SOURCE_SECONDS}",
        "-c:v", "libx264", "-c:a", "aac", str(path),
    )
    return path


def overlay(folder: Path, seconds: float, colour: str) -> Overlay:
    """Half see-through frames of one colour, numbered like the overlay renderer's."""
    folder.mkdir()
    ffmpeg("-v", "error", "-f", "lavfi", "-i", f"color=c={colour}@0.5:size={SIZE}:rate={FPS}:duration={seconds},format=rgba",
           "-start_number", "0", str(folder / FRAME_NAME))
    return Overlay(folder, seconds)


@pytest.fixture(scope="module")
def edited(source, tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("edit")
    dest = folder / "edited.mp4"
    intro = overlay(folder / "intro", INTRO_SECONDS, "red")
    outro = overlay(folder / "outro", OUTRO_SECONDS, "blue")
    add_intro_and_outro(source, probe(source), intro, outro, dest)
    return dest


def shrunk_frame(video: Path, seconds: float, size: str) -> bytes:
    """The frame at `seconds`, scaled down to `size` by averaging, as RGB bytes."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(video), "-frames:v", "1",
         "-vf", f"scale={size}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True,
    ).stdout


def mean_rgb(video: Path, seconds: float) -> tuple[int, int, int]:
    return tuple(shrunk_frame(video, seconds, "1:1"))


def difference(video: Path, first: float, second: float) -> int:
    """How much two frames differ: the largest change of any colour of a 32x18 version of them."""
    return max(abs(a - b) for a, b in zip(shrunk_frame(video, first, "32:18"), shrunk_frame(video, second, "32:18")))


def max_volume_db(video: Path, start: float, end: float) -> float:
    report = ffmpeg("-ss", str(start), "-to", str(end), "-i", str(video), "-map", "0:a",
                    "-af", "volumedetect", "-f", "null", "-").stderr
    return float(re.search(r"max_volume: (-?[\d.]+|-inf) dB", report)[1])


def test_adds_the_end_card_after_the_video(edited):
    info = probe(edited)

    assert info.seconds == pytest.approx(SOURCE_SECONDS + OUTRO_SECONDS, abs=1 / FPS)
    assert info.fps == Fraction(FPS)
    assert (info.width, info.height) == (320, 180)


def test_draws_the_intro_over_the_start(source, edited):
    before, after = mean_rgb(source, 0.2), mean_rgb(edited, 0.2)

    assert after[0] > before[0] + 40
    assert mean_rgb(edited, INTRO_SECONDS + 0.5) == pytest.approx(mean_rgb(source, INTRO_SECONDS + 0.5), abs=3)


def test_holds_the_last_frame_under_the_outro(edited):
    red, green, blue = mean_rgb(edited, SOURCE_SECONDS + 0.5)

    assert blue > red + 40 and blue > green + 40
    assert difference(edited, 0.6, 1.6) > 40
    assert difference(edited, SOURCE_SECONDS + 0.1, SOURCE_SECONDS + OUTRO_SECONDS - 0.1) < 6


def test_keeps_the_game_sound_and_silences_the_end_card(edited):
    assert max_volume_db(edited, 0.5, 1.4) > -20
    assert max_volume_db(edited, SOURCE_SECONDS + 0.05, SOURCE_SECONDS + OUTRO_SECONDS) < -60


def test_reports_a_video_ffmpeg_cannot_read(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_text("not a video")

    with pytest.raises(EditFailed):
        probe(broken)
