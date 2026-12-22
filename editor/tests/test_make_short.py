"""The shorts of a video's matches picked, made and recorded, on a fake DB. Needs ffmpeg, ffprobe and Playwright's
Chromium."""

import dataclasses
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import UUID

import pytest
from playwright.sync_api import Error as BrowserError

from autohighlights_common.highlights import (
    CaptureState,
    FrameTimeStatus,
    MatchGoals,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    Short,
    ShortMedia,
    ShortPick,
    ShortStage,
    ShortState,
    SkipReason,
)
from autohighlights_common.jobs import JobExit
from autohighlights_common.matches import Match, MatchPlayer, Player
from autohighlights_common.media import DISK_FULL, failure, probe
from autohighlights_common.settings import EditorJobSettings, ShortsSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.videos import Video

import shorts
from media import Render
from shorts import PARTIAL_DIR_NAME, RENDERED_DIR_NAME, SHORT_FILE_NAME, make_shorts, pov_name

EXAMPLE = example_settings(EditorJobSettings)
# 10 s at least, so a goal with its default window, 15 s, makes a short of a render this short.
SETTINGS = EXAMPLE.model_copy(update={"shorts": EXAMPLE.shorts.model_copy(
    update={"enabled": True, "width": 720, "height": 1280, "preset": "ultrafast", "label": "", "min_seconds": 10})})
RENDER_SECONDS = 20
MATCH_IDS = (1, 2, 3)
KEYS = {match_id: f"v7-m{match_id}-abcdef12" for match_id in MATCH_IDS}
TOM = ReplayPlayer("Steam|1|0", "tom", "blue", "steam", "1", "")
RIVAL = MatchPlayer("Rival", "orange")
# The POV player as the game showed them in each match: none in the last one.
PLAYERS = {1: (MatchPlayer("  Tom   the  Great ", "blue", pov=True), RIVAL),
           2: (MatchPlayer("Tommy", "blue", pov=True), RIVAL),
           3: (MatchPlayer("tom", "blue"), RIVAL)}
VIDEO = Video(7, Player("tom", "steam", "1"),
              tuple(Match(match_id, 7, UUID(int=match_id), "https://example/replay", None, PLAYERS[match_id])
                    for match_id in MATCH_IDS))


def goal(event_id: int, order: int, at: float) -> ReplayEvent:
    """Tom's goal shown `at` seconds into its match's render."""
    return ReplayEvent(order, 0, "tom", "blue", ScorerMatch.RESOLVED, TOM, True, FrameTimeStatus.OK,
                       at - RENDER_SECONDS, None, id=event_id)


# A goal 14 s into match 1's render and one 16 s into match 2's, 15 s plays, and two in match 3's, a 9 s play and a 7 s
# one cut short by the end of the render.
GOALS = {1: MatchGoals(1, CaptureState.COMPLETE, (goal(11, 1, 14),)),
         2: MatchGoals(2, CaptureState.COMPLETE, (goal(21, 1, 16),)),
         3: MatchGoals(3, CaptureState.COMPLETE, (goal(31, 1, 6), goal(32, 2, 18)))}


class FakeHighlights:
    """HighlightRepository's short methods, on the shorts of one video in memory. A short's ID is its match's."""

    def __init__(self, goals: Mapping[int, MatchGoals] = GOALS, saved: Mapping[int, Short] | None = None):
        self.goals = dict(goals)
        self.shorts = dict(saved or {})
        self.rendered_again_ids: set[int] = set()
        self.picks: list[int] = []

    def match_goals(self, match_id: int) -> MatchGoals:
        return self.goals[match_id]

    def save_pick(self, match_id: int, pick: ShortPick, settings: ShortsSettings) -> Short:
        self.picks.append(match_id)
        state = ShortState.SKIPPED if pick.skip_reason else ShortState.PENDING_RENDER
        self.shorts[match_id] = Short(match_id, match_id, KEYS[match_id], state, settings.model_dump(mode="json"),
                                      pick.layout, pick.skip_reason, pick.plays)
        return self.shorts[match_id]

    def short_of(self, match_id: int) -> Short | None:
        return self.shorts.get(match_id)

    def rendered_again(self, short_id: int) -> bool:
        return short_id in self.rendered_again_ids

    def mark_short_rendered(self, short_id: int, video_path: str, media: ShortMedia) -> None:
        short = self._unrendered(short_id)
        self.shorts[short_id] = dataclasses.replace(short, state=ShortState.RENDERED, attempts=short.attempts + 1,
                                                    error=None, video_path=video_path, media=media)

    def mark_render_failed(self, short_id: int, error: str) -> None:
        short = self._unrendered(short_id)
        self.shorts[short_id] = dataclasses.replace(short, state=ShortState.FAILED, failed_stage=ShortStage.RENDER,
                                                    error=error, attempts=short.attempts + 1)

    def record_render_retry(self, short_id: int, error: str) -> None:
        short = self._unrendered(short_id)
        self.shorts[short_id] = dataclasses.replace(short, attempts=short.attempts + 1, error=error)

    def states(self) -> list[ShortState | None]:
        return [short.state if (short := self.shorts.get(match_id)) else None for match_id in MATCH_IDS]

    def _unrendered(self, short_id: int) -> Short:
        short = self.shorts[short_id]
        assert short.state == ShortState.PENDING_RENDER
        return short


def make_render(folder: Path, match: Match) -> Render:
    path = folder / f"{match.ballchasing_id}.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={RENDER_SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={RENDER_SECONDS}",
        "-c:v", "libx264", "-c:a", "aac", str(path),
    ], check=True)
    return Render(match, path, folder / "unused.boost.csv", probe(path))


@pytest.fixture(scope="module")
def renders(tmp_path_factory) -> list[Render]:
    folder = tmp_path_factory.mktemp("renders")
    return [make_render(folder, match) for match in VIDEO.matches]


@pytest.fixture(scope="module")
def made(renders, tmp_path_factory) -> tuple[Path, FakeHighlights, list[Short]]:
    """The video's shorts made from nothing, with their labels: the folder of shorts, the DB they were recorded in,
    and what make_shorts returned."""
    shorts_dir = tmp_path_factory.mktemp("shorts")
    highlights = FakeHighlights()
    labelled = SETTINGS.model_copy(update={"shorts": SETTINGS.shorts.model_copy(update={"label": "{name}"})})
    return shorts_dir, highlights, make_shorts(VIDEO, renders, highlights, shorts_dir, labelled)


@pytest.fixture
def pending(made) -> FakeHighlights:
    """The DB of the video's shorts picked but not made yet, with the settings `made` used except for their label."""
    _, done, _ = made
    return FakeHighlights(saved={match_id: dataclasses.replace(
        short, state=ShortState.PENDING_RENDER, attempts=0, video_path=None, media=None,
        settings=SETTINGS.shorts.model_dump(mode="json")) for match_id, short in done.shorts.items()})


def leave_pending(highlights: FakeHighlights, match_id: int) -> Short:
    """Leave only the short of `match_id` waiting to be rendered: the others are ready. Returns it."""
    for other, short in highlights.shorts.items():
        if other != match_id:
            highlights.shorts[other] = dataclasses.replace(short, state=ShortState.READY)
    return highlights.shorts[match_id]


@pytest.fixture
def renders_none(monkeypatch):
    """Fail the test if a short is encoded."""
    def render_short(*args, **kwargs):
        raise AssertionError("A short was encoded.")
    monkeypatch.setattr(shorts, "render_short", render_short)


def render_with(monkeypatch, made, effects: Mapping[int, Callable[[Path], None]] = {}) -> None:
    """Have each short's encoding do the effect of its match, or copy the short `made` made for it."""
    shorts_dir, _, _ = made
    by_key = {KEYS[match_id]: effect for match_id, effect in effects.items()}

    def render_short(plays, label, dest, fps, settings):
        key = dest.parent.name
        if key in by_key:
            by_key[key](dest)
        else:
            shutil.copyfile(shorts_dir / RENDERED_DIR_NAME / key / SHORT_FILE_NAME, dest)
    monkeypatch.setattr(shorts, "render_short", render_short)


def raising(error: Exception):
    def effect(dest: Path) -> None:
        dest.write_bytes(b"half a short")
        raise error
    return effect


def event_ids(highlights: FakeHighlights) -> list[list[int]]:
    return [[play.event_id for play in highlights.shorts[match_id].plays] for match_id in MATCH_IDS]


def test_each_match_gets_a_short_of_its_own_goals_picked_made_and_recorded(made, capsys):
    shorts_dir, highlights, returned = made

    assert highlights.picks == list(MATCH_IDS)
    assert returned == [highlights.shorts[match_id] for match_id in MATCH_IDS]
    assert event_ids(highlights) == [[11], [21], [31, 32]]
    for match_id, seconds in zip(MATCH_IDS, (15, 15, 16)):
        short = highlights.shorts[match_id]
        assert short.state == ShortState.RENDERED and short.attempts == 1
        assert short.video_path == f"{RENDERED_DIR_NAME}/{KEYS[match_id]}/{SHORT_FILE_NAME}"
        assert sorted(path.name for path in (shorts_dir / RENDERED_DIR_NAME / short.key).iterdir()) == [
            SHORT_FILE_NAME]
        assert (short.media.width, short.media.height, short.media.fps) == (720, 1280, 30.0)
        assert short.media.duration_seconds == pytest.approx(seconds, abs=0.1)
    assert list((shorts_dir / PARTIAL_DIR_NAME).iterdir()) == []


def test_the_label_shows_the_pov_player_name_of_the_short_s_match_with_its_spaces_squeezed():
    assert [pov_name(match, VIDEO, {}) for match in VIDEO.matches] == ["Tom the Great", "Tommy", "tom"]


def test_the_label_shows_the_name_the_scraper_s_list_gives_the_video_s_player():
    listed = {("steam", "1"): "  Dark  Lord "}

    assert [pov_name(match, VIDEO, listed) for match in VIDEO.matches] == ["Dark Lord"] * 3


def test_each_short_is_labelled_with_its_own_match_s_pov_name(pending, renders, made, tmp_path, monkeypatch):
    names = []
    monkeypatch.setattr(shorts, "draw_label", lambda name, *args: names.append(name))
    render_with(monkeypatch, made)

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert names == ["Tom the Great", "Tommy", "tom"]


def test_picked_shorts_are_made_with_their_own_picks_and_never_picked_again(pending, renders, made, tmp_path,
                                                                           monkeypatch):
    plays = event_ids(pending)
    render_with(monkeypatch, made)

    returned = make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.picks == []
    assert [short.state for short in returned] == [ShortState.RENDERED] * 3
    assert event_ids(pending) == plays
    assert all((tmp_path / short.video_path).is_file() for short in returned)


def test_a_short_made_before_the_job_stopped_is_recorded_without_making_it_again(pending, renders, made, tmp_path,
                                                                                 renders_none, capsys):
    shorts_dir, _, _ = made
    leave_pending(pending, 1)
    kept = tmp_path / RENDERED_DIR_NAME / KEYS[1] / SHORT_FILE_NAME
    kept.parent.mkdir(parents=True)
    shutil.copyfile(shorts_dir / RENDERED_DIR_NAME / KEYS[1] / SHORT_FILE_NAME, kept)

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.states() == [ShortState.RENDERED, ShortState.READY, ShortState.READY] and kept.is_file()
    assert "Short 1:  " in (out := capsys.readouterr().out) and "made before the job stopped, checked and kept" in out


def test_a_broken_short_left_by_a_stopped_job_is_made_again(pending, renders, made, tmp_path, monkeypatch, capsys):
    shorts_dir, _, _ = made
    leave_pending(pending, 1)
    broken = tmp_path / RENDERED_DIR_NAME / KEYS[1] / SHORT_FILE_NAME
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"not a video")
    (tmp_path / PARTIAL_DIR_NAME / KEYS[1]).mkdir(parents=True)
    (tmp_path / PARTIAL_DIR_NAME / KEYS[1] / "left.png").write_bytes(b"")
    render_with(monkeypatch, made)

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.shorts[1].state == ShortState.RENDERED and pending.shorts[1].attempts == 1
    assert broken.stat().st_size == (shorts_dir / RENDERED_DIR_NAME / KEYS[1] / SHORT_FILE_NAME).stat().st_size
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []
    assert "is made again, as it isn't as made" in capsys.readouterr().out


@pytest.mark.parametrize("state", [ShortState.RENDERED, ShortState.FAILED, ShortState.SKIPPED])
def test_shorts_no_longer_waiting_to_be_made_are_left_as_they_are(pending, renders, tmp_path, renders_none, state,
                                                                  capsys):
    pending.shorts = {match_id: dataclasses.replace(short, state=state) for match_id, short in pending.shorts.items()}

    assert [short.state for short in make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)] == [state] * 3
    assert pending.picks == []
    out = capsys.readouterr().out
    assert all(f"Short {number}:  already {state}" in out for number in (1, 2, 3))


@pytest.mark.parametrize("goals, reason, logged", [
    (MatchGoals(1, CaptureState.COMPLETE), SkipReason.NO_ELIGIBLE_GOALS,
     "none, as its player scored no goal timed on its render"),
    (MatchGoals(1, CaptureState.PROBLEM, problem="The frames log ends 2.00 s early."), SkipReason.NO_TRUSTWORTHY_GOALS,
     "none, as its goals weren't captured: The frames log ends 2.00 s early."),
    (MatchGoals(1, CaptureState.UNAVAILABLE), SkipReason.NO_TRUSTWORTHY_GOALS,
     "none, as its goals weren't captured: it was rendered before the renderer captured goals."),
    (MatchGoals(1, CaptureState.COMPLETE, (goal(11, 1, 3),)), SkipReason.UNDER_MIN_LENGTH,
     "none, as its player's goals can't fill shorts.min_seconds"),
])
def test_a_match_that_gives_no_short_is_skipped_with_why_and_the_others_go_on(renders, made, tmp_path, monkeypatch,
                                                                             capsys, goals, reason, logged):
    highlights = FakeHighlights(goals=GOALS | {1: goals})
    render_with(monkeypatch, made, {1: raising(AssertionError("A skipped short was encoded."))})

    make_shorts(VIDEO, renders, highlights, tmp_path, SETTINGS)

    assert highlights.states() == [ShortState.SKIPPED, ShortState.RENDERED, ShortState.RENDERED]
    assert highlights.shorts[1].skip_reason == reason
    assert f"Short 1:  {logged}" in capsys.readouterr().out


def test_a_temporary_error_exits_to_be_tried_again_and_the_rerun_goes_on_from_that_short(renders, made, tmp_path,
                                                                                         monkeypatch):
    highlights = FakeHighlights()
    render_with(monkeypatch, made, {2: raising(failure(["ffmpeg"], -9, ""))})

    with pytest.raises(SystemExit) as stopped:
        make_shorts(VIDEO, renders, highlights, tmp_path, SETTINGS)

    assert stopped.value.code == JobExit.TEMPORARY
    assert highlights.states() == [ShortState.RENDERED, ShortState.PENDING_RENDER, None]
    assert highlights.shorts[2].attempts == 1 and "ffmpeg" in highlights.shorts[2].error
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []

    render_with(monkeypatch, made)
    make_shorts(VIDEO, renders, highlights, tmp_path, SETTINGS)

    assert highlights.picks == list(MATCH_IDS)
    assert highlights.states() == [ShortState.RENDERED] * 3
    assert [highlights.shorts[match_id].attempts for match_id in MATCH_IDS] == [1, 2, 1]


def test_chromium_failing_on_the_label_counts_a_try_too(pending, renders, tmp_path, monkeypatch):
    leave_pending(pending, 1)

    def draw_label(*args):
        raise BrowserError("Target closed")
    monkeypatch.setattr(shorts, "draw_label", draw_label)

    with pytest.raises(SystemExit) as stopped:
        make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert stopped.value.code == JobExit.TEMPORARY
    assert pending.shorts[1].attempts == 1 and "Target closed" in pending.shorts[1].error


def test_the_last_try_failing_fails_the_short_and_the_others_go_on(pending, renders, made, tmp_path, monkeypatch,
                                                                   capsys):
    pending.shorts[2] = dataclasses.replace(pending.shorts[2], attempts=2, error="The try before.")
    killed = failure(["ffmpeg"], -9, "")
    render_with(monkeypatch, made, {2: raising(killed)})

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.states() == [ShortState.RENDERED, ShortState.FAILED, ShortState.RENDERED]
    assert pending.shorts[2].attempts == 3
    assert pending.shorts[2].error == f"Gave up after 3 tries. The last one: {killed}"
    assert "Warning:  short 2 failed: Gave up after 3 tries." in capsys.readouterr().out
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []


def test_a_full_disk_exits_without_counting_a_try(pending, renders, made, tmp_path, monkeypatch):
    leave_pending(pending, 1)
    render_with(monkeypatch, made, {1: raising(failure(["ffmpeg"], 1, f"Error writing trailer: {DISK_FULL}"))})

    with pytest.raises(SystemExit) as stopped:
        make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert stopped.value.code == JobExit.SETUP
    assert pending.shorts[1].state == ShortState.PENDING_RENDER and pending.shorts[1].attempts == 0


@pytest.mark.parametrize("effect, error", [
    (raising(failure(["ffmpeg"], 1, "Invalid data found when processing input")), "Making it failed: "),
    (lambda dest: dest.write_bytes(b"not a video"), "Making it failed: ffprobe exited with code 1"),
])
def test_a_short_that_cannot_be_made_fails_and_the_others_go_on(pending, renders, made, tmp_path, monkeypatch, capsys,
                                                                effect, error):
    render_with(monkeypatch, made, {1: effect})

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.states() == [ShortState.FAILED, ShortState.RENDERED, ShortState.RENDERED]
    failed = pending.shorts[1]
    assert failed.failed_stage == ShortStage.RENDER and failed.attempts == 1 and failed.error.startswith(error)
    assert not (tmp_path / RENDERED_DIR_NAME / KEYS[1]).exists()
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []
    assert "Warning:  short 1 failed: " in (out := capsys.readouterr().out)
    assert "The other shorts and the full video go on." in out


def test_a_short_not_as_planned_fails(pending, renders, made, tmp_path, monkeypatch):
    short = leave_pending(pending, 1)
    longer = dataclasses.replace(short.plays[0], end_seconds=short.plays[0].end_seconds + 1)
    pending.shorts[1] = dataclasses.replace(short, plays=(longer,))
    render_with(monkeypatch, made)

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.shorts[1].state == ShortState.FAILED and "is not as made" in pending.shorts[1].error


@pytest.mark.parametrize("change, error", [
    (lambda highlights: highlights.rendered_again_ids.add(1),
     "Its match was rendered again since its plays were picked."),
    (lambda highlights: highlights.shorts.update({1: dataclasses.replace(
        highlights.shorts[1], settings={**highlights.shorts[1].settings, "max_attempts": 0})}),
     "The settings it was picked with no longer apply: max_attempts: "),
])
def test_a_short_whose_pick_no_longer_applies_fails(pending, renders, tmp_path, renders_none, change, error):
    leave_pending(pending, 1)
    change(pending)

    make_shorts(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.shorts[1].state == ShortState.FAILED and pending.shorts[1].error.startswith(error)
