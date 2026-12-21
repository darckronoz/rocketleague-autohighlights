import json
from fractions import Fraction
from pathlib import Path

import pytest

from autohighlights_common import media
from autohighlights_common.jobs import JobExit
from autohighlights_common.media import (
    AudioStream,
    MediaDetails,
    MediaError,
    VideoInfo,
    VideoStream,
    exit_unless_match_fault,
    failure,
    machine_fault,
    probe,
    probe_details,
)

VIDEO = Path("render.mp4")
STREAM = {"avg_frame_rate": "60/1", "width": 1920, "height": 1080, "duration": "300.5"}
PICTURE = {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 1080, "height": 1920,
           "r_frame_rate": "60/1", "avg_frame_rate": "60/1", "start_time": "0.000000", "duration": "42.500000"}
SOUND = {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "start_time": "0.000000",
         "duration": "42.517000"}
FORMAT = {"duration": "42.517000", "size": "12345678"}


def answering(monkeypatch, info: dict | str) -> None:
    """ffprobe answers `info`."""
    output = info if isinstance(info, str) else json.dumps(info)
    monkeypatch.setattr(media, "run", lambda command: output)


def probed(monkeypatch, info: dict | str) -> VideoInfo:
    answering(monkeypatch, info)
    return probe(VIDEO)


def detailed(monkeypatch, info: dict | str) -> MediaDetails:
    answering(monkeypatch, info)
    return probe_details(VIDEO)


def test_failure_keeps_the_exit_code_and_error_output():
    error = failure(["ffmpeg", "-i", "in.mp4"], 1, "line 1\nline 2\n")

    assert str(error) == "ffmpeg exited with code 1: line 1\nline 2"
    assert (error.returncode, error.stderr) == (1, "line 1\nline 2\n")


def test_probe_reads_the_stream(monkeypatch):
    assert probed(monkeypatch, {"streams": [STREAM]}) == VideoInfo(300.5, Fraction(60), 1920, 1080)


def test_probe_takes_the_file_duration_when_the_stream_has_none(monkeypatch):
    stream = {key: value for key, value in STREAM.items() if key != "duration"}

    assert probed(monkeypatch, {"streams": [stream], "format": {"duration": "12"}}).seconds == 12


def test_probe_fails_when_there_is_no_video_stream(monkeypatch):
    with pytest.raises(MediaError, match=r"^render\.mp4 has no video stream\.$"):
        probed(monkeypatch, {"streams": []})


@pytest.mark.parametrize("info", [
    {"streams": [{**STREAM, "avg_frame_rate": "0/0"}]},
    {"streams": [{key: value for key, value in STREAM.items() if key != "duration"}], "format": {}},
    {"streams": [{**STREAM, "width": "wide"}]},
    "not json",
])
def test_probe_fails_on_output_it_cannot_read(monkeypatch, info):
    with pytest.raises(MediaError, match=r"^ffprobe could not tell the length, frame rate and size of render\.mp4"):
        probed(monkeypatch, info)


@pytest.mark.parametrize("field", [{"avg_frame_rate": "0/1"}, {"duration": "0"}, {"width": 0}])
def test_probe_fails_on_a_length_frame_rate_or_size_of_zero(monkeypatch, field):
    with pytest.raises(MediaError, match=r"^ffprobe reports a length, frame rate or size of 0 or less"):
        probed(monkeypatch, {"streams": [{**STREAM, **field}]})


def test_probe_details_reads_the_first_video_and_audio_streams_and_the_file(monkeypatch):
    other_sound = {**SOUND, "codec_name": "opus"}

    assert detailed(monkeypatch, {"streams": [SOUND, PICTURE, other_sound], "format": FORMAT}) == MediaDetails(
        VideoStream("h264", "yuv420p", 1080, 1920, Fraction(60), Fraction(60), 0.0, 42.5),
        AudioStream("aac", 48000, 0.0, 42.517),
        42.517,
        12345678,
    )


def test_probe_details_tells_a_file_without_sound(monkeypatch):
    assert detailed(monkeypatch, {"streams": [PICTURE], "format": FORMAT}).audio is None


def test_probe_details_takes_the_file_duration_when_a_stream_has_none(monkeypatch):
    picture = {key: value for key, value in PICTURE.items() if key != "duration"}

    assert detailed(monkeypatch, {"streams": [picture, SOUND], "format": FORMAT}).video.seconds == 42.517


def test_probe_details_fails_when_there_is_no_video_stream(monkeypatch):
    with pytest.raises(MediaError, match=r"^render\.mp4 has no video stream\.$"):
        detailed(monkeypatch, {"streams": [SOUND], "format": FORMAT})


@pytest.mark.parametrize("info", [
    {"streams": [{**PICTURE, "r_frame_rate": "0/0"}, SOUND], "format": FORMAT},
    {"streams": [{key: value for key, value in PICTURE.items() if key != "pix_fmt"}], "format": FORMAT},
    {"streams": [PICTURE, {**SOUND, "sample_rate": "fast"}], "format": FORMAT},
    {"streams": [PICTURE, SOUND], "format": {"duration": "42.5"}},
    ["not", "an", "object"],
    "not json",
])
def test_probe_details_fails_on_output_it_cannot_read(monkeypatch, info):
    with pytest.raises(MediaError, match=r"^ffprobe could not tell the streams of render\.mp4"):
        detailed(monkeypatch, info)


@pytest.mark.parametrize("info", [
    {"streams": [{**PICTURE, "avg_frame_rate": "0/1"}, SOUND], "format": FORMAT},
    {"streams": [PICTURE, {**SOUND, "duration": "0"}], "format": FORMAT},
    {"streams": [PICTURE, SOUND], "format": {**FORMAT, "size": "0"}},
])
def test_probe_details_fails_on_a_length_frame_rate_or_size_of_zero(monkeypatch, info):
    with pytest.raises(MediaError, match=r"^ffprobe reports a length, frame rate, size or sample rate of 0 or less"):
        detailed(monkeypatch, info)


def test_exit_unless_match_fault_exits_temporary_when_ffmpeg_was_killed(capsys):
    with pytest.raises(SystemExit) as exited:
        exit_unless_match_fault(failure(["ffmpeg"], -9, ""))

    assert exited.value.code == JobExit.TEMPORARY
    assert capsys.readouterr().err.strip() == "ffmpeg exited with code -9."


def test_exit_unless_match_fault_exits_setup_when_the_disk_is_full():
    error = failure(["ffmpeg"], 1, f"Error writing trailer of out.mp4: {media.DISK_FULL}")

    with pytest.raises(SystemExit) as exited:
        exit_unless_match_fault(error)

    assert exited.value.code == JobExit.SETUP


@pytest.mark.parametrize("error", [failure(["ffmpeg"], 1, "Invalid data found when processing input"),
                                   MediaError("render.mp4 has no video stream.")])
def test_exit_unless_match_fault_returns_when_the_video_is_at_fault(error):
    exit_unless_match_fault(error)


@pytest.mark.parametrize("error, code", [
    (failure(["ffmpeg"], -9, ""), JobExit.TEMPORARY),
    (failure(["ffmpeg"], 1, f"Error writing trailer of out.mp4: {media.DISK_FULL}"), JobExit.SETUP),
    (failure(["ffmpeg"], 1, "Invalid data found when processing input"), None),
])
def test_machine_fault_tells_how_to_exit_when_the_machine_is_at_fault(error, code):
    assert machine_fault(error) == code
