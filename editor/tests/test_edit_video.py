"""A whole video edited from short generated renders. Needs ffmpeg, ffprobe and Playwright's Chromium."""

import subprocess
import sys
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from uuid import UUID

import pytest

from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import PRIVATE_PLAYLIST, RANKED_PLAYLIST, Match, MatchPlayer, Player
from autohighlights_common.media import VideoInfo
from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video, VideoQueue

import edit_video
from edit_video import MatchFailed, edit, find_renders

SETTINGS = example_settings(EditorJobSettings)
PLAYERS = (MatchPlayer("tom", "blue", pov=True), MatchPlayer("Rival", "orange"))
PLAYER = Player("tom", "steam", "1")
SECONDS = 5
OUTRO_SECONDS = 5


def match(match_id: int, players: tuple[MatchPlayer, ...] = PLAYERS, playlist: str | None = RANKED_PLAYLIST) -> Match:
    return Match(match_id, 7, UUID(int=match_id), "https://example/replay", None, players, playlist=playlist)


def video(*matches: Match) -> Video:
    return Video(7, PLAYER, matches)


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
        drawn.append((page, dict(query).get("number"), dict(query).get("header")))
        return original(self, page, query, info, folder)

    monkeypatch.setattr(edit_video.OverlayRenderer, "render", spy)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    for match_id in (1, 2):
        render(tmp_path, match_id)

    private = [match(2, playlist=PRIVATE_PLAYLIST), match(1, playlist=PRIVATE_PLAYLIST)]
    info = edit(PLAYER, find_renders(video(*private), tmp_path), tmp_path / "7.mp4", work_dir, SETTINGS)

    assert info.seconds == pytest.approx(2 * SECONDS + OUTRO_SECONDS, abs=1 / 30)
    assert (tmp_path / "7.mp4").is_file()
    header = SETTINGS.editor.texts.private_header
    assert drawn == [("intro", "1", header), ("intro", "2", header), ("outro", None, None)]
    assert not list(work_dir.glob("overlays_*"))


def test_the_intro_and_the_hud_show_the_listed_names_while_the_boost_has_the_game_s(tmp_path, monkeypatch):
    drawn = {}

    def spy_on(method, query_of):
        original = getattr(edit_video.OverlayRenderer, method)

        def spy(self, *args):
            page, query = query_of(args)
            drawn[page] = [(key, value) for key, value in query if key in ("blue", "orange", "pov")]
            return original(self, *args)

        monkeypatch.setattr(edit_video.OverlayRenderer, method, spy)

    spy_on("render", lambda args: args[:2])
    spy_on("render_hud", lambda args: ("hud", args[0]))
    render(tmp_path, 1)
    players = (PLAYERS[0], MatchPlayer("Rival", "orange", platform="steam", platform_id="2"))
    scraper = SETTINGS.scraper.model_copy(update={"players": ["Dark | steam:1", "Zen | steam:2"]})

    edit(PLAYER, find_renders(video(match(1, players)), tmp_path), tmp_path / "7.mp4", tmp_path,
         SETTINGS.model_copy(update={"scraper": scraper}))

    listed = [("blue", "Dark"), ("orange", "Zen"), ("pov", "0")]
    assert drawn == {"intro": listed, "outro": [], "hud": listed}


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
        edit(PLAYER, find_renders(video(match(1), match(2)), tmp_path), tmp_path / "7.mp4", tmp_path, SETTINGS)

    assert (no_players.value.match.id, no_boost.value.match.id) == (1, 2)


@pytest.mark.parametrize("playlist", [None, "ranked-standard"])
def test_a_match_of_no_playlist_the_intro_has_a_header_for_fails_itself(tmp_path, playlist):
    for match_id in (1, 2):
        render(tmp_path, match_id)

    with pytest.raises(MatchFailed, match=f"The match's playlist, {playlist}, has no header for the intro") as error:
        find_renders(video(match(1), match(2, playlist=playlist)), tmp_path)

    assert error.value.match.id == 2


@pytest.fixture
def job(tmp_path, monkeypatch) -> list:
    """Run the editor on a fake DB with one video to claim, with what it does recorded instead of done, in the list
    this returns."""
    done = []

    class Repository:
        @classmethod
        def from_env(cls):
            done.append(cls.__name__)
            return cls()

        @classmethod
        def check_connection(cls):
            done.append("check")

        def __enter__(self):
            return self

        def __exit__(self, *raised):
            return None

        @contextmanager
        def claim_next_video(self, queue):
            done.append(queue)
            yield video(match(1))

    class MatchRepository(Repository):
        pass

    class HighlightRepository(Repository):
        pass

    def make_video(video, renders, edits_dir, settings, matches):
        done.append("video")
        dest = edits_dir / "7.mp4"
        dest.write_bytes(b"")
        return VideoInfo(60.0, Fraction(60), 320, 180), dest

    monkeypatch.setattr(edit_video, "MatchRepository", MatchRepository)
    monkeypatch.setattr(edit_video, "HighlightRepository", HighlightRepository)
    monkeypatch.setattr(edit_video, "find_renders", lambda video, renders_dir: [])
    monkeypatch.setattr(edit_video, "make_shorts", lambda *args: done.append("shorts"))
    monkeypatch.setattr(edit_video, "make_video", make_video)
    for name in ("RENDERS_DIR", "EDITS_DIR", "SHORTS_DIR"):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(name, str(tmp_path / name))
    return done


def run_editor(monkeypatch, shorts: bool, *args: str) -> None:
    settings = SETTINGS.model_copy(update={"shorts": SETTINGS.shorts.model_copy(update={"enabled": shorts})})
    monkeypatch.setenv("EDITOR_SETTINGS", settings.model_dump_json())
    monkeypatch.setattr(sys, "argv", ["edit_video.py", *args])
    edit_video.main()


def test_with_shorts_on_the_shorts_are_made_before_the_full_video(job, monkeypatch):
    run_editor(monkeypatch, True)

    assert job == ["MatchRepository", VideoQueue.EDIT, "HighlightRepository", "shorts", "video"]


def test_with_shorts_off_the_editor_never_touches_shorts(job, monkeypatch):
    monkeypatch.delenv("SHORTS_DIR")

    run_editor(monkeypatch, False)

    assert job == ["MatchRepository", VideoQueue.EDIT, "video"]


def test_shorts_only_makes_the_shorts_of_a_video_waiting_for_them_and_nothing_else(job, monkeypatch, capsys):
    run_editor(monkeypatch, True, "--shorts-only")

    assert job == ["MatchRepository", VideoQueue.SHORT, "HighlightRepository", "shorts"]
    assert "Saved:" not in capsys.readouterr().out


def test_shorts_only_with_shorts_off_is_a_setup_error(job, monkeypatch, capsys):
    with pytest.raises(SystemExit) as stopped:
        run_editor(monkeypatch, False, "--shorts-only")

    assert stopped.value.code == JobExit.SETUP and job == []
    assert "Set shorts.enabled = true" in capsys.readouterr().err


def test_check_with_shorts_on_needs_a_folder_for_them(job, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SHORTS_DIR", str(tmp_path / "missing"))

    with pytest.raises(SystemExit) as stopped:
        run_editor(monkeypatch, True, "--check")

    assert stopped.value.code == JobExit.SETUP and job == ["check"]
    assert "is not a folder this job can write to. Check folders.shorts" in capsys.readouterr().err
