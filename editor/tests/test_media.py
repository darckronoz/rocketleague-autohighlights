"""restore_speed on short generated videos. Needs ffmpeg and ffprobe on the PATH."""

import re
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from media import EditFailed, probe, restore_speed

SOURCE_SECONDS = 2
RECORD_FPS = 240
TONE_HZ = 1000


def ffmpeg(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *args], check=True, capture_output=True, text=True)


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    """A video like a fast render: H.264 at 240 fps with B-frames, and a steady tone for the game sound."""
    path = tmp_path_factory.mktemp("renders") / "render.mp4"
    ffmpeg(
        "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate={RECORD_FPS}:duration={SOURCE_SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency={TONE_HZ}:sample_rate=48000:duration={SOURCE_SECONDS}",
        "-c:v", "libx264", "-bf", "2", "-c:a", "aac", str(path),
    )
    return path


def audio_seconds(video: Path) -> float:
    return float(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=duration", "-of", "csv=p=0",
         str(video)], check=True, capture_output=True, text=True,
    ).stdout)


def frame_hashes(video: Path) -> list[str]:
    lines = ffmpeg("-v", "error", "-i", str(video), "-map", "0:v", "-f", "framemd5", "-").stdout.splitlines()
    return [line.rsplit(",", 1)[1].strip() for line in lines if not line.startswith("#")]


def stream_tick_rate(video: Path) -> Fraction:
    """The frame rate tag inside the H.264 stream, as time_scale / num_units_in_tick."""
    trace = ffmpeg("-i", str(video), "-map", "0:v", "-frames:v", "1", "-c", "copy",
                   "-bsf:v", "trace_headers", "-f", "null", "-").stderr
    time_scale = re.search(r"time_scale\s.*=\s*(\d+)", trace)[1]
    units = re.search(r"num_units_in_tick\s.*=\s*(\d+)", trace)[1]
    return Fraction(int(time_scale), int(units))


def tone_hz(video: Path) -> float:
    lines = ffmpeg(
        "-v", "error", "-i", str(video), "-map", "0:a",
        "-af", "pan=mono|c0=c0,aspectralstats=measure=centroid,"
               "ametadata=print:key=lavfi.aspectralstats.1.centroid:file=-",
        "-f", "null", "-",
    ).stdout.splitlines()
    centroids = [float(line.split("=")[1]) for line in lines if "centroid" in line]
    return sum(centroids) / len(centroids)


@pytest.mark.parametrize("speed", [2, 4])
def test_slows_the_video_down_without_changing_its_frames(source, tmp_path, speed):
    edited = tmp_path / "edited.mp4"

    restore_speed(source, edited, speed)

    info = probe(edited)
    assert info.fps == Fraction(RECORD_FPS, speed)
    assert stream_tick_rate(edited) == 2 * info.fps
    assert info.seconds == pytest.approx(SOURCE_SECONDS * speed, abs=0.1)
    assert audio_seconds(edited) == pytest.approx(SOURCE_SECONDS * speed, abs=0.1)
    assert frame_hashes(edited) == frame_hashes(source)


def test_keeps_the_audio_pitch(source, tmp_path):
    edited = tmp_path / "edited.mp4"

    restore_speed(source, edited, 4)

    assert tone_hz(edited) == pytest.approx(TONE_HZ, rel=0.05)


def test_copies_a_video_rendered_at_normal_speed(source, tmp_path):
    edited = tmp_path / "edited.mp4"

    restore_speed(source, edited, 1)

    assert edited.read_bytes() == source.read_bytes()


def test_reports_a_video_ffmpeg_cannot_read(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_text("not a video")

    with pytest.raises(EditFailed):
        restore_speed(broken, tmp_path / "edited.mp4", 2)
