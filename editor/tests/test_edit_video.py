"""A whole video edited from short generated renders. Needs ffmpeg, ffprobe and Playwright's Chromium."""

import subprocess
from pathlib import Path
from uuid import UUID

import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import Match, MatchPlayer, Player
from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video

import edit_video
from edit_video import MatchFailed, edit, find_renders

SETTINGS = example_settings(EditorJobSettings)
PLAYERS = (MatchPlayer("tom", "blue", pov=True), MatchPlayer("Rival", "orange"))
SECONDS = 5
OUTRO_SECONDS = 5


def match(match_id: int, players: tuple[MatchPlayer, ...] = PLAYERS) -> Match:
    return Match(match_id, 7, UUID(int=match_id), "https://example/replay", None, players)


def video(*matches: Match) -> Video:
    return Video(7, Player("tom", "steam", "1"), matches)


def render(folder: Path, match_id: int, size: str = "320x180", fps: int = 30) -> None:
    """What the renderer leaves for a match."""
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={SECONDS}",
        "-c:v", "libx264", "-c:a", "aac", str(folder / f"{UUID(int=match_id)}.mp4"),
    ], check=True)
    (folder / f"{UUID(int=match_id)}.boost.csv").write_text(f"seconds,tom,Rival\n-{SECONDS},33,33\n-1,50,0\n")


def test_a_video_has_every_match_in_order_and_one_outro(tmp_path, monkeypatch):
    drawn = []
    original = edit_video.OverlayRenderer.render

    def spy(self, page, query, info, folder):
        drawn.append((page, dict(query).get("number")))
        return original(self, page, query, info, folder)

    monkeypatch.setattr(edit_video.OverlayRenderer, "render", spy)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    for match_id in (1, 2):
        render(tmp_path, match_id)

    info = edit(find_renders(video(match(2), match(1)), tmp_path), tmp_path / "7.mp4", work_dir, SETTINGS)

    assert info.seconds == pytest.approx(2 * SECONDS + OUTRO_SECONDS, abs=1 / 30)
    assert (tmp_path / "7.mp4").is_file()
    assert drawn == [("intro", "1"), ("intro", "2"), ("outro", None)]
    assert not list(work_dir.glob("overlays_*"))


def test_renders_come_in_the_order_their_matches_play(tmp_path):
    for match_id in (1, 2):
        render(tmp_path, match_id)

    assert [each.match.id for each in find_renders(video(match(2), match(1)), tmp_path)] == [2, 1]


def test_a_missing_render_stops_the_run_without_failing_the_match(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        find_renders(video(match(1)), tmp_path)

    assert exit_info.value.code == JobExit.SETUP
    assert "Rendered video not found" in capsys.readouterr().err


@pytest.mark.parametrize("other, listed", [
    ({"size": "640x360"}, "match 1 is 320x180 at 30 fps, match 2 is 640x360 at 30 fps"),
    ({"fps": 60}, "match 1 is 320x180 at 30 fps, match 2 is 320x180 at 60 fps"),
])
def test_renders_that_cannot_be_joined_stop_the_run_before_any_editing(tmp_path, capsys, other, listed):
    render(tmp_path, 1)
    render(tmp_path, 2, **other)

    with pytest.raises(SystemExit) as exit_info:
        find_renders(video(match(1), match(2)), tmp_path)

    assert exit_info.value.code == JobExit.SETUP
    assert listed in capsys.readouterr().err


def test_a_broken_render_fails_its_own_match(tmp_path):
    render(tmp_path, 1)
    (tmp_path / f"{UUID(int=2)}.mp4").write_text("not a video")

    with pytest.raises(MatchFailed, match="Edit failed: ffprobe exited") as error:
        find_renders(video(match(1), match(2)), tmp_path)

    assert error.value.match.id == 2


def test_a_match_without_players_or_boost_fails_itself(tmp_path):
    for match_id in (1, 2):
        render(tmp_path, match_id)
    (tmp_path / f"{UUID(int=2)}.boost.csv").unlink()

    with pytest.raises(MatchFailed, match="players") as no_players:
        find_renders(video(match(1, players=()), match(2)), tmp_path)
    with pytest.raises(MatchFailed, match="boost") as no_boost:
        edit(find_renders(video(match(1), match(2)), tmp_path), tmp_path / "7.mp4", tmp_path, SETTINGS)

    assert (no_players.value.match.id, no_boost.value.match.id) == (1, 2)
