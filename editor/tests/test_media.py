"""add_overlays and join on short generated videos and overlays. Needs ffmpeg and ffprobe on the PATH."""

import itertools
import re
import shutil
import subprocess
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import pytest

from autohighlights_common.media import MediaError, probe
from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings

from media import FRAME_NAME, Box, Cut, HudStream, Layer, Overlay, add_overlays, join

SETTINGS = example_settings(EditorJobSettings).editor
HUD_FADE_SECONDS = SETTINGS.hud_fade_seconds

SIZE = "320x180"
FPS = 60
SOURCE_SECONDS = 2
INTRO_SECONDS = 0.5
OUTRO_SECONDS = 1
HUD_BOX = Box(16, 16, 64, 32)
HUD_FRAME = bytes((0, 255, 0, 255)) * HUD_BOX.width * HUD_BOX.height
# Clear of the HUD.
LOWER_HALF = Box(0, 90, 320, 90)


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


def hud(frames: int) -> HudStream:
    """An opaque green HUD."""
    return HudStream(HUD_BOX, itertools.repeat(HUD_FRAME, frames))


@pytest.fixture(scope="module")
def overlays(tmp_path_factory) -> tuple[Overlay, Overlay]:
    folder = tmp_path_factory.mktemp("overlays")
    return overlay(folder / "intro", INTRO_SECONDS, "red"), overlay(folder / "outro", OUTRO_SECONDS, "blue")


@pytest.fixture(scope="module")
def edited(source, overlays, tmp_path_factory) -> Path:
    """The last part of a video: with the outro."""
    dest = tmp_path_factory.mktemp("edit") / "edited.mov"
    add_overlays(source, probe(source), hud(SOURCE_SECONDS * FPS), *overlays, dest, SETTINGS)
    return dest


@pytest.fixture(scope="module")
def first_part(source, overlays, tmp_path_factory) -> Path:
    """A part that another one follows: without the outro."""
    dest = tmp_path_factory.mktemp("edit") / "first.mov"
    add_overlays(source, probe(source), hud(SOURCE_SECONDS * FPS), overlays[0], None, dest, SETTINGS)
    return dest


@pytest.fixture(scope="module")
def joined(first_part, edited, tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("join")
    parts = [folder / f"part_{number}.mov" for number in (1, 2, 3)]
    for part, made in zip(parts, (first_part, first_part, edited)):
        shutil.copy(made, part)
    join(parts, folder / "joined.mp4", SETTINGS)
    return folder / "joined.mp4"


def shrunk_frame(video: Path, seconds: float, size: str, box: Box | None = None) -> bytes:
    """The frame at `seconds`, or its `box`, scaled down to `size` by averaging, as RGB bytes."""
    crop = f"crop={box.width}:{box.height}:{box.x}:{box.y}," if box else ""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(video), "-frames:v", "1",
         "-vf", f"{crop}scale={size}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True,
    ).stdout


def every_frame(video: Path) -> list[bytes]:
    """Every frame of the video, scaled down to 160x90, as grey bytes."""
    size = 160 * 90
    output = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", "scale=160:90", "-f", "rawvideo",
                             "-pix_fmt", "gray", "-"], check=True, capture_output=True).stdout
    return [output[start:start + size] for start in range(0, len(output), size)]


def distance(one: bytes, other: bytes) -> int:
    return sum(abs(a - b) for a, b in zip(one, other))


def mean_rgb(video: Path, seconds: float, box: Box | None = None) -> tuple[int, int, int]:
    return tuple(shrunk_frame(video, seconds, "1:1", box))


def hud_shows(video: Path, seconds: float) -> bool:
    red, green, blue = mean_rgb(video, seconds, HUD_BOX)
    return green > red + 150 and green > blue + 150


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
    after_intro = INTRO_SECONDS + 0.5
    assert mean_rgb(edited, after_intro, LOWER_HALF) == pytest.approx(mean_rgb(source, after_intro, LOWER_HALF), abs=3)


def test_shows_the_hud_from_the_end_of_the_intro_until_the_end_card(edited):
    assert not hud_shows(edited, INTRO_SECONDS - HUD_FADE_SECONDS - 0.1)
    assert hud_shows(edited, INTRO_SECONDS + 0.1)
    assert hud_shows(edited, SOURCE_SECONDS - 0.1)
    assert not hud_shows(edited, SOURCE_SECONDS + HUD_FADE_SECONDS + 0.1)


def test_holds_the_last_frame_under_the_outro(edited):
    red, green, blue = mean_rgb(edited, SOURCE_SECONDS + 0.5)

    assert blue > red + 40 and blue > green + 40
    assert difference(edited, 0.6, 1.6) > 40
    end_card = SOURCE_SECONDS + HUD_FADE_SECONDS + 0.1
    assert difference(edited, end_card, SOURCE_SECONDS + OUTRO_SECONDS - 0.1) < 6


def test_keeps_the_game_sound_and_silences_the_end_card(edited):
    assert max_volume_db(edited, 0.5, 1.4) > -20
    assert max_volume_db(edited, SOURCE_SECONDS + 0.05, SOURCE_SECONDS + OUTRO_SECONDS) < -60


def test_a_part_without_the_outro_is_as_long_as_the_render_and_keeps_the_hud_until_its_end(first_part):
    assert probe(first_part).seconds == pytest.approx(SOURCE_SECONDS, abs=0.001)
    assert not hud_shows(first_part, INTRO_SECONDS - HUD_FADE_SECONDS - 0.1)
    assert hud_shows(first_part, INTRO_SECONDS + 0.1)
    assert hud_shows(first_part, SOURCE_SECONDS - 1 / FPS)


def test_the_parts_are_joined_one_after_the_other_without_encoding_the_video_again(joined, first_part, edited):
    info = probe(joined)

    assert info.seconds == pytest.approx(3 * SOURCE_SECONDS + OUTRO_SECONDS, abs=1 / FPS)
    assert (info.fps, info.width, info.height) == (Fraction(FPS), 320, 180)
    # The very same pictures: the second part's intro, and the last one's end card.
    assert shrunk_frame(joined, SOURCE_SECONDS + 0.2, "32:18") == shrunk_frame(first_part, 0.2, "32:18")
    assert shrunk_frame(joined, 3 * SOURCE_SECONDS + 0.5, "32:18") == shrunk_frame(edited, SOURCE_SECONDS + 0.5, "32:18")


def test_every_frame_of_the_joined_video_lasts_the_same(joined):
    times = [float(line.strip(",")) for line in subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "frame=pts_time", "-of", "csv=p=0",
         str(joined)], check=True, capture_output=True, text=True).stdout.split()]

    assert len(times) == (3 * SOURCE_SECONDS + OUTRO_SECONDS) * FPS
    assert all(after - before == pytest.approx(1 / FPS, abs=0.0005) for before, after in itertools.pairwise(times))


def test_each_match_s_sound_fades_out_and_the_next_one_starts_at_its_own_time(joined):
    for start in (0, SOURCE_SECONDS, 2 * SOURCE_SECONDS):
        assert max_volume_db(joined, start + 0.1, start + 0.5) > -20
        assert max_volume_db(joined, start + SOURCE_SECONDS - 0.05, start + SOURCE_SECONDS - 0.03) < -30


def test_encodes_with_the_quality_preset_and_sound_bitrate_of_the_settings(source, overlays, edited, tmp_path):
    settings = SETTINGS.model_copy(update={"crf": 40, "preset": "ultrafast", "audio_bitrate_kbps": 64})
    part, dest = tmp_path / "part.mov", tmp_path / "joined.mp4"

    add_overlays(source, probe(source), hud(SOURCE_SECONDS * FPS), *overlays, part, settings)
    join([part], dest, settings)

    # x264 writes the options it encoded with into the video.
    assert b"crf=40.0" in dest.read_bytes() and b"cabac=0" in dest.read_bytes()
    assert part.stat().st_size < edited.stat().st_size
    sound = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=bit_rate",
                            "-of", "csv=p=0", str(dest)], check=True, capture_output=True, text=True).stdout
    assert int(sound) <= 70_000


def test_reports_parts_that_cannot_be_joined(tmp_path):
    with pytest.raises(MediaError, match="ffmpeg exited"):
        join([tmp_path / "missing.mov"], tmp_path / "joined.mp4", SETTINGS)


def test_reports_a_video_ffmpeg_cannot_read(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_text("not a video")

    with pytest.raises(MediaError):
        probe(broken)


def test_reports_ffmpeg_failing_while_the_hud_streams(overlays, source, tmp_path):
    with pytest.raises(MediaError, match="ffmpeg exited"):
        add_overlays(tmp_path / "missing.mp4", probe(source), hud(10**9), *overlays, tmp_path / "edited.mov", SETTINGS)


def test_stops_ffmpeg_when_the_hud_fails(overlays, source, tmp_path):
    def broken() -> Iterator[bytes]:
        yield HUD_FRAME
        raise RuntimeError("no more HUD")

    with pytest.raises(RuntimeError, match="no more HUD"):
        add_overlays(source, probe(source), HudStream(HUD_BOX, broken()), *overlays, tmp_path / "edited.mov", SETTINGS)


def test_a_cut_part_has_exactly_its_frames_and_its_sound_fades_at_both_ends(source, tmp_path):
    dest = tmp_path / "cut.mov"
    add_overlays(source, probe(source), None, None, None, dest, SETTINGS.model_copy(update={"audio_fade_seconds": 0.2}),
                 Cut(31, 70))

    assert probe(dest).seconds == pytest.approx(70 / FPS, abs=0.001)
    shown, original = every_frame(dest), every_frame(source)
    assert len(shown) == 70
    for frame in (0, 35, 69):
        assert min(range(len(original)), key=lambda index: distance(original[index], shown[frame])) == 31 + frame
    assert max_volume_db(dest, 0.4, 0.8) > -20
    assert max_volume_db(dest, 0, 0.01) < -30 and max_volume_db(dest, 70 / FPS - 0.01, 70 / FPS) < -30


def test_a_part_with_only_the_outro_has_no_hud_and_joins_one_with_everything(source, overlays, first_part, tmp_path):
    parts = [tmp_path / "first.mov", tmp_path / "last.mov"]
    shutil.copy(first_part, parts[0])
    add_overlays(source, probe(source), None, None, overlays[1], parts[1], SETTINGS, Cut(0, FPS))
    join(parts, tmp_path / "joined.mp4", SETTINGS)

    joined = tmp_path / "joined.mp4"
    assert probe(joined).seconds == pytest.approx(SOURCE_SECONDS + 1 + OUTRO_SECONDS, abs=1 / FPS)
    assert not hud_shows(joined, SOURCE_SECONDS + 0.5)
    red, green, blue = mean_rgb(joined, SOURCE_SECONDS + 1.5)
    assert blue > red + 40 and blue > green + 40


@pytest.fixture(scope="module")
def flash(tmp_path_factory) -> Path:
    """An opaque animation of 6 frames: 3 red ones, then 3 blue ones."""
    folder = tmp_path_factory.mktemp("flash")
    ffmpeg("-v", "error", "-f", "lavfi", "-i", f"color=c=red:size={SIZE}:rate={FPS}", "-f", "lavfi", "-i",
           f"color=c=blue:size={SIZE}:rate={FPS}", "-filter_complex",
           "[0]trim=end_frame=3[a];[1]trim=end_frame=3[b];[a][b]concat,format=rgba", "-start_number", "0",
           str(folder / FRAME_NAME))
    return folder


def colours(video: Path) -> str:
    """Each frame of the video as one letter: r or b if the flash covers it with red or blue, else a dot."""
    output = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", "scale=8:8:flags=area", "-f", "rawvideo",
                             "-pix_fmt", "rgb24", "-"], check=True, capture_output=True).stdout
    letters = ""
    for start in range(0, len(output), 192):
        pixels = [output[index:index + 3] for index in range(start, start + 192, 3)]
        red = all(r > 200 and g < 60 and b < 60 for r, g, b in pixels)
        blue = all(b > 200 and g < 60 and r < 60 for r, g, b in pixels)
        letters += "r" if red else "b" if blue else "."
    return letters


def test_a_layer_shows_its_own_frames_exactly_where_it_starts(source, flash, tmp_path):
    dest = tmp_path / "part.mov"

    add_overlays(source, probe(source), None, None, None, dest, SETTINGS, Cut(10, 40), [Layer(flash, 36, 1, 4)])

    assert colours(dest) == "." * 36 + "rrbb"


def test_a_layer_that_stays_is_held_to_the_last_frame(source, flash, tmp_path):
    dest = tmp_path / "part.mov"

    add_overlays(source, probe(source), None, None, None, dest, SETTINGS, Cut(10, 40), [Layer(flash, 5, 2, 2, True)])

    assert colours(dest) == "." * 5 + "r" + "b" * 34


def test_a_layer_that_stays_is_gone_under_the_end_card(source, flash, tmp_path):
    clear = tmp_path / "clear"
    clear.mkdir()
    ffmpeg("-v", "error", "-f", "lavfi", "-i", f"color=c=black@0:size={SIZE}:rate={FPS}:duration=1,format=rgba",
           "-start_number", "0", str(clear / FRAME_NAME))
    dest = tmp_path / "part.mov"

    add_overlays(source, probe(source), None, None, Overlay(clear, 1), dest, SETTINGS, Cut(0, 30),
                 [Layer(flash, 0, 5, 1, True)])

    shown = colours(dest)
    faded = 30 + round(HUD_FADE_SECONDS * FPS)
    assert len(shown) == 90 and shown[:30] == "b" * 30 and shown[faded + 1:] == "." * (89 - faded)
