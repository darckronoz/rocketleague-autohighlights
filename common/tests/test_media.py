import json
from fractions import Fraction
from pathlib import Path

import pytest

from autohighlights_common import media
from autohighlights_common.jobs import JobExit
from autohighlights_common.media import MediaError, VideoInfo, exit_unless_match_fault, failure, probe

VIDEO = Path("render.mp4")
STREAM = {"avg_frame_rate": "60/1", "width": 1920, "height": 1080, "duration": "300.5"}


def probed(monkeypatch, info: dict | str) -> VideoInfo:
    output = info if isinstance(info, str) else json.dumps(info)
    monkeypatch.setattr(media, "run", lambda command: output)
    return probe(VIDEO)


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
