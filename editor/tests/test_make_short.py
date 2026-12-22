"""A video's short picked, made and recorded, on a fake DB. Needs ffmpeg, ffprobe and Playwright's Chromium."""

import dataclasses
import shutil
import subprocess
from collections.abc import Sequence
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
from shorts import PARTIAL_DIR_NAME, RENDERED_DIR_NAME, SHORT_FILE_NAME, make_short

EXAMPLE = example_settings(EditorJobSettings)
SETTINGS = EXAMPLE.model_copy(update={"shorts": EXAMPLE.shorts.model_copy(
    update={"enabled": True, "width": 720, "height": 1280, "preset": "ultrafast", "label": ""})})
RENDER_SECONDS = 20
KEY = "7-abcdef"
TOM = ReplayPlayer("Steam|1|0", "tom", "blue", "steam", "1", "")
PLAYERS = (MatchPlayer("  Tom   the  Great ", "blue", pov=True), MatchPlayer("Rival", "orange"))
VIDEO = Video(7, Player("tom", "steam", "1"),
              tuple(Match(match_id, 7, UUID(int=match_id), "https://example/replay", None, PLAYERS)
                    for match_id in (1, 2)))
# A goal 14 s into match 1's render and one 16 s into match 2's: 15 s plays, so a 30 s short.
GOALS = [MatchGoals(1, CaptureState.COMPLETE, (
             ReplayEvent(1, 0, "tom", "blue", ScorerMatch.RESOLVED, TOM, True, FrameTimeStatus.OK, 14 - RENDER_SECONDS,
                         None, id=11),)),
         MatchGoals(2, CaptureState.COMPLETE, (
             ReplayEvent(1, 0, "tom", "blue", ScorerMatch.RESOLVED, TOM, True, FrameTimeStatus.OK, 16 - RENDER_SECONDS,
                         None, id=21),))]


class FakeHighlights:
    """HighlightRepository's short methods, on one short in memory."""

    def __init__(self, goals: Sequence[MatchGoals] = GOALS, short: Short | None = None,
                 rerendered: Sequence[int] = ()):
        self.goals = {each.match_id: each for each in goals}
        self.short = short
        self.rerendered = list(rerendered)
        self.picks = 0

    def match_goals(self, match_ids: Sequence[int]) -> list[MatchGoals]:
        return [self.goals[match_id] for match_id in match_ids]

    def save_pick(self, video_id: int, pick: ShortPick, settings: ShortsSettings) -> Short:
        self.picks += 1
        state = ShortState.SKIPPED if pick.skip_reason else ShortState.PENDING_RENDER
        self.short = Short(1, video_id, KEY, state, settings.model_dump(mode="json"), pick.layout, pick.skip_reason,
                           pick.plays)
        return self.short

    def short_of(self, video_id: int) -> Short | None:
        return self.short

    def rerendered_matches(self, short_id: int) -> list[int]:
        return self.rerendered

    def mark_short_rendered(self, short_id: int, video_path: str, media: ShortMedia) -> None:
        self._update(state=ShortState.RENDERED, attempts=self.short.attempts + 1, error=None)
        self.video_path, self.media = video_path, media

    def mark_render_failed(self, short_id: int, error: str) -> None:
        self._update(state=ShortState.FAILED, failed_stage=ShortStage.RENDER, error=error,
                     attempts=self.short.attempts + 1)

    def record_render_retry(self, short_id: int, error: str) -> None:
        self._update(attempts=self.short.attempts + 1, error=error)

    def _update(self, **changes) -> None:
        assert self.short.state == ShortState.PENDING_RENDER
        self.short = dataclasses.replace(self.short, **changes)


def make_render(folder: Path, match_id: int) -> Render:
    path = folder / f"{UUID(int=match_id)}.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={RENDER_SECONDS}",
        "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={RENDER_SECONDS}",
        "-c:v", "libx264", "-c:a", "aac", str(path),
    ], check=True)
    return Render(VIDEO.matches[match_id - 1], path, folder / "unused.boost.csv", probe(path))


@pytest.fixture(scope="module")
def renders(tmp_path_factory) -> list[Render]:
    folder = tmp_path_factory.mktemp("renders")
    return [make_render(folder, match_id) for match_id in (1, 2)]


@pytest.fixture(scope="module")
def made(renders, tmp_path_factory) -> tuple[Path, FakeHighlights]:
    """A short made from nothing, with its label: the folder of shorts and the DB it was recorded in."""
    shorts_dir = tmp_path_factory.mktemp("shorts")
    highlights = FakeHighlights()
    labelled = SETTINGS.model_copy(update={"shorts": SETTINGS.shorts.model_copy(update={"label": "{name}"})})
    make_short(VIDEO, renders, highlights, shorts_dir, labelled)
    return shorts_dir, highlights


@pytest.fixture
def pending(made) -> FakeHighlights:
    """The DB of a short picked but not made yet, with the settings `made` used except for its label."""
    _, done = made
    return FakeHighlights(short=dataclasses.replace(done.short, state=ShortState.PENDING_RENDER, attempts=0,
                                                    settings=SETTINGS.shorts.model_dump(mode="json")))


@pytest.fixture
def made_file(made) -> Path:
    shorts_dir, _ = made
    return shorts_dir / RENDERED_DIR_NAME / KEY / SHORT_FILE_NAME


@pytest.fixture
def renders_none(monkeypatch):
    """Fail the test if the short is encoded."""
    def render_short(*args, **kwargs):
        raise AssertionError("The short was encoded.")
    monkeypatch.setattr(shorts, "render_short", render_short)


def render_with(monkeypatch, effect) -> None:
    """Have the short's encoding raise or do `effect(dest)` instead."""
    def render_short(plays, label, dest, fps, settings):
        effect(dest)
    monkeypatch.setattr(shorts, "render_short", render_short)


def raising(error: Exception):
    def effect(dest: Path) -> None:
        dest.write_bytes(b"half a short")
        raise error
    return effect


def test_a_short_is_picked_made_and_recorded_before_the_full_video(made, capsys):
    shorts_dir, highlights = made

    assert highlights.picks == 1
    assert highlights.short.state == ShortState.RENDERED and highlights.short.attempts == 1
    assert [play.match_id for play in highlights.short.plays] == [1, 2]
    assert highlights.video_path == f"{RENDERED_DIR_NAME}/{KEY}/{SHORT_FILE_NAME}"
    assert sorted(path.name for path in (shorts_dir / RENDERED_DIR_NAME / KEY).iterdir()) == [SHORT_FILE_NAME]
    assert list((shorts_dir / PARTIAL_DIR_NAME).iterdir()) == []
    assert (highlights.media.width, highlights.media.height, highlights.media.fps) == (720, 1280, 30.0)
    assert highlights.media.duration_seconds == pytest.approx(30, abs=0.03)


def test_the_label_shows_the_pov_player_name_with_its_spaces_squeezed():
    assert shorts.pov_name(VIDEO) == "Tom the Great"


def test_a_picked_short_is_made_with_its_own_pick(pending, renders, made_file, tmp_path, monkeypatch):
    plays = pending.short.plays
    render_with(monkeypatch, lambda dest: shutil.copyfile(made_file, dest))

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert pending.picks == 0
    assert short.state == ShortState.RENDERED and short.plays == plays
    assert (tmp_path / pending.video_path).is_file()


def test_a_short_made_before_the_job_stopped_is_recorded_without_making_it_again(pending, renders, made_file,
                                                                                 tmp_path, renders_none, capsys):
    kept = tmp_path / RENDERED_DIR_NAME / KEY / SHORT_FILE_NAME
    kept.parent.mkdir(parents=True)
    shutil.copyfile(made_file, kept)

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert short.state == ShortState.RENDERED and kept.is_file()
    assert "made before the job stopped, checked and kept" in capsys.readouterr().out


def test_a_broken_short_left_by_a_stopped_job_is_made_again(pending, renders, made_file, tmp_path, monkeypatch, capsys):
    broken = tmp_path / RENDERED_DIR_NAME / KEY / SHORT_FILE_NAME
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"not a video")
    (tmp_path / PARTIAL_DIR_NAME / KEY).mkdir(parents=True)
    (tmp_path / PARTIAL_DIR_NAME / KEY / "left.png").write_bytes(b"")
    render_with(monkeypatch, lambda dest: shutil.copyfile(made_file, dest))

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert short.state == ShortState.RENDERED and short.attempts == 1
    assert broken.stat().st_size == made_file.stat().st_size
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []
    assert "is made again, as it isn't as made" in capsys.readouterr().out


@pytest.mark.parametrize("state", [ShortState.RENDERED, ShortState.FAILED, ShortState.SKIPPED])
def test_a_short_no_longer_waiting_to_be_made_is_left_as_it_is(pending, renders, tmp_path, renders_none, state,
                                                               capsys):
    pending.short = dataclasses.replace(pending.short, state=state)

    assert make_short(VIDEO, renders, pending, tmp_path, SETTINGS).state == state
    assert pending.picks == 0
    assert f"Short:    already {state}" in capsys.readouterr().out


def test_a_video_without_its_player_goals_gets_no_short(renders, tmp_path, renders_none, capsys):
    highlights = FakeHighlights(goals=[MatchGoals(1, CaptureState.COMPLETE), MatchGoals(2, CaptureState.UNAVAILABLE)])

    short = make_short(VIDEO, renders, highlights, tmp_path, SETTINGS)

    assert short.state == ShortState.SKIPPED and short.skip_reason == SkipReason.NO_ELIGIBLE_GOALS
    out = capsys.readouterr().out
    assert "match 00000000-0000-0000-0000-000000000002 gives no plays" in out
    assert "Short:    none, as its player scored no goal timed on the video" in out


def test_a_temporary_error_counts_a_try_and_exits_to_be_tried_again(pending, renders, tmp_path, monkeypatch):
    render_with(monkeypatch, raising(failure(["ffmpeg"], -9, "")))

    with pytest.raises(SystemExit) as stopped:
        make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert stopped.value.code == JobExit.TEMPORARY
    assert pending.short.state == ShortState.PENDING_RENDER and pending.short.attempts == 1
    assert "ffmpeg" in pending.short.error
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []


def test_chromium_failing_on_the_label_counts_a_try_too(pending, renders, tmp_path, monkeypatch):
    def draw_label(*args):
        raise BrowserError("Target closed")
    monkeypatch.setattr(shorts, "draw_label", draw_label)

    with pytest.raises(SystemExit) as stopped:
        make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert stopped.value.code == JobExit.TEMPORARY
    assert pending.short.attempts == 1 and "Target closed" in pending.short.error


def test_the_last_try_failing_fails_the_short_and_the_job_goes_on(pending, renders, tmp_path, monkeypatch, capsys):
    pending.short = dataclasses.replace(pending.short, attempts=2, error="The try before.")
    killed = failure(["ffmpeg"], -9, "")
    render_with(monkeypatch, raising(killed))

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert short.state == ShortState.FAILED and short.attempts == 3
    assert short.error == f"Gave up after 3 tries. The last one: {killed}"
    assert "Warning:  the short failed: Gave up after 3 tries." in capsys.readouterr().out
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []


def test_a_full_disk_exits_without_counting_a_try(pending, renders, tmp_path, monkeypatch):
    render_with(monkeypatch, raising(failure(["ffmpeg"], 1, f"Error writing trailer: {DISK_FULL}")))

    with pytest.raises(SystemExit) as stopped:
        make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert stopped.value.code == JobExit.SETUP
    assert pending.short.state == ShortState.PENDING_RENDER and pending.short.attempts == 0


@pytest.mark.parametrize("effect, error", [
    (raising(failure(["ffmpeg"], 1, "Invalid data found when processing input")), "Making it failed: "),
    (lambda dest: dest.write_bytes(b"not a video"), "Making it failed: ffprobe exited with code 1"),
])
def test_a_short_that_cannot_be_made_fails_and_the_job_goes_on(pending, renders, tmp_path, monkeypatch, capsys, effect,
                                                               error):
    render_with(monkeypatch, effect)

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert short.state == ShortState.FAILED and short.failed_stage == ShortStage.RENDER and short.attempts == 1
    assert short.error.startswith(error)
    assert not (tmp_path / RENDERED_DIR_NAME / KEY).exists()
    assert list((tmp_path / PARTIAL_DIR_NAME).iterdir()) == []
    assert "The full video goes on." in capsys.readouterr().out


def test_a_short_not_as_planned_fails(pending, renders, made_file, tmp_path, monkeypatch):
    first = pending.short.plays[0]
    longer = dataclasses.replace(first, end_seconds=first.end_seconds + 1)
    pending.short = dataclasses.replace(pending.short, plays=(longer, *pending.short.plays[1:]))
    render_with(monkeypatch, lambda dest: shutil.copyfile(made_file, dest))

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert short.state == ShortState.FAILED and "is not as made" in short.error


@pytest.mark.parametrize("change, error", [
    (lambda highlights: setattr(highlights, "rerendered", [2]),
     "Matches [2] were rendered again since its plays were picked."),
    (lambda highlights: setattr(highlights, "short", dataclasses.replace(
        highlights.short, plays=(dataclasses.replace(highlights.short.plays[0], match_id=3),)
                                + highlights.short.plays[1:])),
     "Matches [3] left the video before it was rendered."),
    (lambda highlights: setattr(highlights, "short", dataclasses.replace(
        highlights.short, settings={**highlights.short.settings, "max_attempts": 0})),
     "The settings it was picked with no longer apply: max_attempts: "),
])
def test_a_short_whose_plays_no_longer_match_their_renders_fails(pending, renders, tmp_path, renders_none, change,
                                                                 error):
    change(pending)

    short = make_short(VIDEO, renders, pending, tmp_path, SETTINGS)

    assert short.state == ShortState.FAILED and short.error.startswith(error)
