"""The video of a top edited from short generated clips. Needs ffmpeg, ffprobe and Playwright's Chromium."""

import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest
from playwright.sync_api import Error as BrowserError

from autohighlights_common.highlights import (
    FrameTimeStatus,
    GoalScore,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    ShotSurface,
)
from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import MatchPlayer, Player
from autohighlights_common.media import MediaError, probe
from autohighlights_common.settings import EditorJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.tops import ClipView, Top, TopClip, TopGoal

import edit_top
from edit_top import find_clips, goal_starts, not_ready

SCRAPER = example_settings(EditorJobSettings).scraper.model_copy(update={"players": ["Zen | steam:1"]})
SETTINGS = example_settings(EditorJobSettings).model_copy(update={"scraper": SCRAPER})
FPS = 30
FILE_SECONDS = 5
OUTRO_SECONDS = 5
# From 4 s before the end of the file to 0.5 s before it, and from 2 s to 0.5 s.
SHOWN = {ClipView.PLAYER: (-4.0, -1.0, -0.5), ClipView.REPLAY: (-2.0, -1.0, -0.5)}
SHOWN_SECONDS = {ClipView.PLAYER: 3.5, ClipView.REPLAY: 1.5}
SMURF = ReplayPlayer("k1", "smurf", "blue", "steam", "1", "")
RIVAL = ReplayPlayer("k2", "rival", "orange", "steam", "2", "")
PLAYERS = (MatchPlayer("rival", "orange", True, "steam", "2"), MatchPlayer("smurf", "blue", False, "steam", "1"))


def goal(event_id: int, scorer: ReplayPlayer = SMURF) -> TopGoal:
    event = ReplayEvent(1, 300, scorer.name, scorer.team, ScorerMatch.RESOLVED, scorer, False, FrameTimeStatus.OK, -40.0,
                        score=GoalScore(ShotSurface.AIR, 400.0, 0, 2), id=event_id)
    return TopGoal(event, event_id, UUID(int=event_id), "https://example/replay", datetime.now(timezone.utc), 1, PLAYERS,
                   Player("rival", "steam", "2"))


TOP = Top(4, 2, 2, (goal(11), goal(12, RIVAL)), (goal(13),))


def clip(event_id: int, view: ClipView) -> TopClip:
    boost = f"{event_id}.boost.csv" if view is ClipView.PLAYER else None
    return TopClip(f"{event_id}-{view}.mp4", boost, *SHOWN[view])


CLIPS = {(each.event.id, view): clip(each.event.id, view) for each in TOP.goals for view in ClipView}


def record(folder: Path, name: str, size: str = "320x180", fps: int = FPS) -> None:
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={FILE_SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={FILE_SECONDS}",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(folder / name),
    ], check=True)


@pytest.fixture
def folders(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """folders.renders with the top's clips, and folders.edits, as the job gets them."""
    renders, edits = tmp_path / "renders", tmp_path / "edits"
    for name, folder in (("RENDERS_DIR", renders), ("EDITS_DIR", edits)):
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    for each in CLIPS.values():
        record(renders, each.video)
        if each.boost:
            # The scorer's boost changes 2 s before the end of the file, which is 2 s into the part shown.
            (renders / each.boost).write_text(f"seconds_to_end,rival,smurf\n-{FILE_SECONDS},33,10\n-2,33,90\n")
    return renders, edits


class FakeTops:
    """The DB, with TOP in progress."""

    def __init__(self):
        self.top: Top | None = TOP
        self.saved = dict(CLIPS)
        self.calls = []

    def from_env(self):
        return nullcontext(self)

    def check_connection(self):
        self.calls.append("check")

    def unfinished_top(self):
        return self.top

    def clips(self, top_id):
        return self.saved

    def add_render_attempt(self, event_id):
        self.calls.append(("failed try", event_id))
        return 1

    def forget_clip(self, event_id, view):
        self.calls.append(("forget", event_id, view))

    def mark_edited(self, top_id, video, starts):
        self.calls.append(("edited", top_id, video, starts))


@pytest.fixture
def tops(monkeypatch) -> FakeTops:
    tops = FakeTops()
    monkeypatch.setattr(edit_top, "TopRepository", tops)
    return tops


def run_job(monkeypatch, *args: str) -> None:
    monkeypatch.setenv("EDITOR_SETTINGS", SETTINGS.model_dump_json())
    monkeypatch.setattr(sys, "argv", ["edit_top.py", *args])
    edit_top.main()


def test_the_goals_play_from_the_last_place_to_the_first_with_one_outro(folders, tops, monkeypatch, capsys):
    drawn, huds, parts, shown = [], [], [], []
    render, render_hud, add = edit_top.OverlayRenderer.render, edit_top.OverlayRenderer.render_hud, edit_top.add_overlays

    def spy_render(self, page, query, info, folder):
        drawn.append((page, dict(query)))
        return render(self, page, query, info, folder)

    def spy_hud(self, query, info):
        huds.append(query)
        return render_hud(self, query, info)

    def spy_add(source, info, hud, card, outro, dest, settings, cut, layers):
        parts.append((source.name, hud is not None, card is not None, outro is not None))
        shown.append([(layer.folder.name, layer.start, layer.first, layer.frames, layer.stays) for layer in layers])
        add(source, info, hud, card, outro, dest, settings, cut, layers)

    monkeypatch.setattr(edit_top.OverlayRenderer, "render", spy_render)
    monkeypatch.setattr(edit_top.OverlayRenderer, "render_hud", spy_hud)
    monkeypatch.setattr(edit_top, "add_overlays", spy_add)

    run_job(monkeypatch)

    one_goal = sum(SHOWN_SECONDS.values())
    video = folders[1] / "top-4.mp4"
    assert drawn == [("replay_transition", {}),
                     ("goal_card", {"place": "2", "name": "rival", "team": "orange"}),
                     ("goal_card", {"place": "1", "name": "Zen", "team": "blue"}), ("outro", {})]
    # The scorer is the POV, not the player the match recorded.
    assert huds == [[("blue", "Zen"), ("orange", "rival"), ("pov", "1")], [("blue", "Zen"), ("orange", "rival"), ("pov", "0")]]
    assert parts == [("12-player.mp4", True, True, False), ("12-replay.mp4", False, False, False),
                     ("11-player.mp4", True, True, False), ("11-replay.mp4", False, False, True)]
    # The card stays small after its 3 s, and the transition's 1.5 s are cut at 0.5 s, on the end of the scorer's clip.
    assert shown == 2 * [[("card", 90, 89, 1, True), ("transition", 90, 0, 15, False)],
                         [("card", 0, 89, 1, True), ("transition", 0, 15, 30, True)]]
    assert probe(video).seconds == pytest.approx(2 * one_goal + OUTRO_SECONDS, abs=1 / FPS)
    assert tops.calls == [("edited", 4, "top-4.mp4", {12: 0.0, 11: one_goal})]
    assert list(folders[1].glob(".partial/*")) == []
    assert "Starts:   0:05 #1 Zen" in capsys.readouterr().out


def test_the_hud_of_a_cut_clip_changes_when_the_boost_did(folders, monkeypatch):
    monkeypatch.setattr(edit_top, "hud_stream", lambda sprites, timeline, players, video: (timeline, players, video))

    class Overlays:
        def render_hud(self, query, info):
            return None

    [_, first] = find_clips(TOP, CLIPS, folders[0], {})
    timeline, players, video = edit_top.scorer_hud(first, Overlays(), {}, SETTINGS.editor)

    assert timeline.seconds == pytest.approx((-1.0, 2.0)) and timeline.values == ((33, 10), (33, 90))
    assert players == PLAYERS and video.seconds == SHOWN_SECONDS[ClipView.PLAYER]


def test_the_starts_are_exact_however_many_goals_come_before(folders):
    source = find_clips(TOP, CLIPS, folders[0], {})[0]
    goals = [replace(source, goal=goal(number)) for number in range(1, 21)]

    assert goal_starts(goals) == {number: (number - 1) * 5.0 for number in range(1, 21)}


@pytest.mark.parametrize("top, clips, reason", [
    (None, {}, "No top is in progress."),
    (replace(TOP, goal_count=3), CLIPS, "Top 2 waits for 1 more goal."),
    (TOP, {key: each for key, each in CLIPS.items() if key != (11, ClipView.REPLAY)},
     "Top 2 waits for 1 clip: --job top_record records them."),
])
def test_a_top_that_is_not_ready_is_not_edited(tops, folders, monkeypatch, capsys, top, clips, reason):
    tops.top, tops.saved = top, clips

    run_job(monkeypatch)

    assert capsys.readouterr().out.strip() == reason
    assert tops.calls == []


def test_an_edited_top_is_only_edited_again_without_its_file(tmp_path):
    edited = replace(TOP, video="top-4.mp4", goals=tuple(replace(each, start_seconds=0.0) for each in TOP.goals))
    assert not_ready(edited, CLIPS, tmp_path) is None

    (tmp_path / "top-4.mp4").touch()
    assert "Top 2 is already edited" in not_ready(edited, CLIPS, tmp_path)
    assert not_ready(replace(edited, goals=TOP.goals), CLIPS, tmp_path) is None


@pytest.mark.parametrize("name, content, view, reason", [
    ("12-replay.mp4", "not a video", ClipView.REPLAY, "ffprobe exited"),
    ("12.boost.csv", "seconds_to_end,someone\n-5,33\n", ClipView.PLAYER, "not of the match's players"),
])
def test_a_clip_at_fault_is_forgotten_so_it_is_recorded_again(tops, folders, monkeypatch, name, content, view, reason):
    (folders[0] / name).write_text(content)

    with pytest.raises(SystemExit) as stopped:
        run_job(monkeypatch)

    assert f"The {view} clip of goal #2 can't be used" in stopped.value.code and reason in stopped.value.code
    assert "Run --job top_record" in stopped.value.code
    assert tops.calls == [("failed try", 12), ("forget", 12, view)]
    assert not (folders[1] / "top-4.mp4").exists()


def test_a_clip_shorter_than_the_part_to_show_is_forgotten(tops, folders, monkeypatch):
    tops.saved[12, ClipView.REPLAY] = replace(CLIPS[12, ClipView.REPLAY], start_to_end=-30, goal_to_end=-20, stop_to_end=-10)

    with pytest.raises(SystemExit, match="too short"):
        run_job(monkeypatch)

    assert tops.calls == [("failed try", 12), ("forget", 12, ClipView.REPLAY)]


def missing(renders: Path) -> None:
    (renders / "11-replay.mp4").unlink()


def another_size(renders: Path) -> None:
    record(renders, "11-replay.mp4", size="640x360")


@pytest.mark.parametrize("spoil, message", [(missing, "was not found"), (another_size, "11-replay.mp4 is 640x360")])
def test_a_missing_clip_or_one_of_another_format_is_a_setup_error(tops, folders, monkeypatch, capsys, spoil, message):
    spoil(folders[0])

    with pytest.raises(SystemExit) as stopped:
        run_job(monkeypatch)

    assert stopped.value.code == JobExit.SETUP and tops.calls == []
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("error", [BrowserError("crashed"), MediaError("ffmpeg was killed", -9)])
def test_a_crash_is_temporary_and_changes_nothing(tops, folders, monkeypatch, error):
    def fail(*args):
        raise error

    monkeypatch.setattr(edit_top.OverlayRenderer, "render", fail)

    with pytest.raises(SystemExit) as stopped:
        run_job(monkeypatch)

    assert stopped.value.code == JobExit.TEMPORARY and tops.calls == []


def test_check_only_makes_sure_the_db_answers_and_the_folder_takes_files(tops, folders, monkeypatch, capsys):
    run_job(monkeypatch, "--check")
    assert tops.calls == ["check"] and "Ready:" in capsys.readouterr().out

    monkeypatch.setenv("EDITS_DIR", str(folders[1] / "missing"))
    with pytest.raises(SystemExit) as stopped:
        run_job(monkeypatch, "--check")
    assert stopped.value.code == JobExit.SETUP and "folders.edits" in capsys.readouterr().err
