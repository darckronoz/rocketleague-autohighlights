"""render_short and check_short on short generated renders. Needs ffmpeg and ffprobe on the PATH."""

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings

from shorts import short_fps
from shorts_media import PlayCut, ShortCheckFailed, check_short, render_short

# Small and quick to encode. The renders are 60 fps, and the short at most 30.
SETTINGS = example_settings(EditorJobSettings).shorts.model_copy(
    update={"width": 720, "height": 1280, "preset": "ultrafast", "max_fps": 30})
RENDER_FPS = 60
FPS = short_fps(Fraction(RENDER_FPS), SETTINGS)
FRAME_SECONDS = float(1 / FPS)
SAMPLE_RATE = 48000
RENDER_SECONDS = 25
# Each render: its colour, the moment it flashes white and beeps, and the play cut from it, in frames of the short.
RENDERS = {
    "red": (10.0, PlayCut(Path("red.mp4"), start=2 * 30, frames=16 * 30)),
    "blue": (12.0, PlayCut(Path("blue.mp4"), start=5 * 30, frames=15 * 30)),
}
# Where each render's flash lands in the short: 10 - 2, then 16 + 12 - 5.
FLASHES = [8.0, 23.0]
FRAMES = sum(play.frames for _, play in RENDERS.values())
LABEL_BOX = (100, 100, 300, 160)


def ffmpeg(*args: str) -> bytes:
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], check=True, capture_output=True).stdout


def make_render(folder: Path, colour: str, flash: float) -> Path:
    """A render of one colour, silent but for a beep while it flashes white."""
    path = folder / f"{colour}.mp4"
    lit = f"between(t,{flash},{flash + 0.1})"
    ffmpeg(
        "-f", "lavfi", "-i", f"color=c={colour}:size=320x180:rate={RENDER_FPS}:duration={RENDER_SECONDS},"
                             f"drawbox=enable='{lit}':color=white:t=fill",
        "-f", "lavfi", "-i", f"aevalsrc='if({lit},0.8*sin(2*PI*1000*t),0)':s={SAMPLE_RATE}:d={RENDER_SECONDS}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
    )
    return path


@pytest.fixture(scope="module")
def plays(tmp_path_factory) -> list[PlayCut]:
    folder = tmp_path_factory.mktemp("renders")
    return [PlayCut(make_render(folder, colour, flash), play.start, play.frames)
            for colour, (flash, play) in RENDERS.items()]


@pytest.fixture(scope="module")
def label(tmp_path_factory) -> Path:
    """A label of the short's size: a white box on a transparent picture."""
    path = tmp_path_factory.mktemp("label") / "label.png"
    image = Image.new("RGBA", (SETTINGS.width, SETTINGS.height), (0, 0, 0, 0))
    image.paste((255, 255, 255, 255), LABEL_BOX)
    image.save(path)
    return path


@pytest.fixture(scope="module")
def short(plays, label, tmp_path_factory) -> Path:
    dest = tmp_path_factory.mktemp("short") / "short.mp4"
    render_short(plays, label, dest, FPS, SETTINGS)
    return dest


def pixel(video: Path, seconds: float, x: int, y: int) -> tuple[int, int, int]:
    return tuple(ffmpeg("-ss", str(seconds), "-i", str(video), "-frames:v", "1", "-vf", f"format=rgb24,crop=1:1:{x}:{y}",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"))


def flash_starts(video: Path) -> list[float]:
    """When the picture turns white, in seconds."""
    brightness = ffmpeg("-i", str(video), "-vf", "scale=1:1:flags=area", "-f", "rawvideo", "-pix_fmt", "gray", "-")
    lit = [value > 200 for value in brightness]
    return [index / FPS for index, on in enumerate(lit) if on and (index == 0 or not lit[index - 1])]


def beep_starts(video: Path) -> list[float]:
    """When the sound starts, after a silence of at least a second, in seconds."""
    raw = ffmpeg("-i", str(video), "-map", "0:a", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-")
    samples = memoryview(raw).cast("h")
    starts, last = [], -SAMPLE_RATE
    for index, sample in enumerate(samples):
        if abs(sample) > 3000:
            if index - last > SAMPLE_RATE:
                starts.append(index / SAMPLE_RATE)
            last = index
    return starts


def test_the_short_is_a_vertical_h264_and_aac_mp4_of_the_planned_length(short):
    media = check_short(short, FRAMES, FPS, SETTINGS)

    assert (media.width, media.height, media.fps) == (720, 1280, 30.0)
    assert media.duration_seconds == pytest.approx(31, abs=0.03)
    assert media.size_bytes == short.stat().st_size


def test_the_picture_and_its_sound_stay_together_after_each_cut(short):
    flashes, beeps = flash_starts(short), beep_starts(short)

    assert flashes == pytest.approx(FLASHES, abs=FRAME_SECONDS)
    assert beeps == pytest.approx(flashes, abs=FRAME_SECONDS)


def test_each_play_shows_its_own_render_sharp_over_a_blurred_copy(short):
    middle_x, middle_y = SETTINGS.width // 2, SETTINGS.height // 2
    for seconds, (red, _, blue) in ((4, (255, 0, 0)), (20, (0, 0, 255))):
        for y in (middle_y, 1200):
            shown = pixel(short, seconds, middle_x, y)
            assert abs(shown[0] - red) < 60 and abs(shown[2] - blue) < 60


def test_the_label_is_drawn_over_the_whole_short(short):
    left, top, right, bottom = LABEL_BOX
    for seconds in (1, 20, 30):
        assert min(pixel(short, seconds, (left + right) // 2, (top + bottom) // 2)) > 230


def test_a_short_without_a_label_is_made_too(plays, tmp_path):
    dest = tmp_path / "short.mp4"

    render_short(plays, None, dest, FPS, SETTINGS)

    assert check_short(dest, FRAMES, FPS, SETTINGS).height == 1280


@pytest.mark.parametrize("frames, settings, problem", [
    (FRAMES, SETTINGS.model_copy(update={"width": 1080, "height": 1920}), "it is 720x1280, not 1080x1920"),
    (FRAMES, SETTINGS.model_copy(update={"max_seconds": 30}), "the picture lasts 31.000 s, out of 30 to 30 s"),
    (FRAMES - 30, SETTINGS, "its picture lasts 31.000 s from 0.000 s, not 30.000 s from 0"),
])
def test_check_short_refuses_a_short_that_is_not_as_planned(short, frames, settings, problem):
    with pytest.raises(ShortCheckFailed, match=problem):
        check_short(short, frames, FPS, settings)


def test_check_short_refuses_a_short_without_sound(short, tmp_path):
    silent = tmp_path / "silent.mp4"
    ffmpeg("-i", str(short), "-an", "-c", "copy", str(silent))

    with pytest.raises(ShortCheckFailed, match="it has no sound"):
        check_short(silent, FRAMES, FPS, SETTINGS)
