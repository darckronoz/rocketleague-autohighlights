"""The top's job with a fake game, OBS, ballchasing and DB."""

from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
import requests

import render_top
from autohighlights_common.highlights import (
    FrameTimeStatus,
    GoalScore,
    ReplayEvent,
    ReplayPlayer,
    ScorerMatch,
    ShotSurface,
)
from autohighlights_common.settings import RendererJobSettings
from autohighlights_common.testing import example_settings
from autohighlights_common.tops import ClipView, Top, TopGoal

from bakkesmod import LoadedReplay
from errors import ReplayFailed, ReplayRejected, SetupError
from events import ReplayGoal, ReplayGoals
from obs import FrameStats
from render_top import TooManyFailures, TopRecorder
from segments import Clip, Segment
from video_log import FrameTick, FrameTime

SETTINGS = example_settings(RendererJobSettings)
SCORER = ReplayPlayer("Steam|1|0", "tom", "blue", "steam", "1", "")
STOPPED_AT = 1700000100.0
PLAYER, REPLAY = ClipView.PLAYER, ClipView.REPLAY


def goal(match: int, order: int = 1, frame: int | None = None, scorer: ReplayPlayer = SCORER) -> TopGoal:
    """The goal `order` of the match, on the frame its replay has it, with the event ID <match>0<order>."""
    event = ReplayEvent(order, frame or 100 * order, scorer.name, "blue", ScorerMatch.RESOLVED, scorer, True,
                        FrameTimeStatus.OK, -40.0, score=GoalScore(ShotSurface.AIR, 500, 0, 2), id=match * 100 + order)
    return TopGoal(event, match, UUID(int=match), f"https://example/{match}",
                   datetime(2026, 12, 26, tzinfo=timezone.utc), 1)


class FakeTops:
    """A top in memory: the goals from the best one, those dropped, their clips and their tries."""

    def __init__(self, *goals: TopGoal, goal_count: int):
        self.goals = list(goals)
        self.goal_count = goal_count
        self.dropped: dict[int, str] = {}
        self.saved: dict = {}
        self.attempts: Counter[int] = Counter()

    def next_top(self, goal_count: int, goals_to_pick_from: int, listed) -> Top:
        goals = [replace(each, render_attempts=self.attempts[each.event.id]) for each in self.goals if each.event.id not in self.dropped]
        return Top(1, 1, self.goal_count, tuple(goals[:self.goal_count]), tuple(goals[self.goal_count:]))

    def clips(self, top_id: int) -> dict:
        return dict(self.saved)

    def save_clip(self, event_id: int, view: ClipView, clip) -> None:
        self.saved[event_id, view] = clip

    def drop_goal(self, top_id: int, event_id: int, reason: str) -> None:
        assert event_id not in self.dropped
        self.dropped[event_id] = reason

    def drop_match_goals(self, top_id: int, match_id: int, reason: str) -> int:
        goals = [each for each in self.goals if each.match_id == match_id and each.event.id not in self.dropped]
        self.dropped |= {each.event.id: reason for each in goals}
        return len(goals)

    def add_render_attempt(self, event_id: int) -> int:
        self.attempts[event_id] += 1
        return self.attempts[event_id]


class FakeGame:
    """Rocket League and OBS. `fail` is called with each (match, frame, view) about to be recorded, to raise."""

    def __init__(self, partial_dir: Path):
        self.partial_dir = partial_dir
        self.loads: list[int] = []
        self.load_error: Exception | None = None
        self.recorded: list[tuple[int, int, str]] = []
        self.fail: Callable[[int, int, str], None] = lambda *_: None
        self.goals = ReplayGoals(tuple(ReplayGoal(100 * order, "tom", "blue") for order in range(1, 21)), {"blue": 20})
        self.view_of = None
        self.segments = {}
        # How long before the goal the scorer's last hit is, if the game has it.
        self.hit_before: float | None = 3.0
        self.hits_asked: list[tuple[str, int, int]] = []

    def scorer_hit(self, cars_log, scorer_key, clip, goal_frame, previous_goal_frame) -> float | None:
        self.hits_asked.append((scorer_key, goal_frame, previous_goal_frame))
        return None if self.hit_before is None else clip.goal.seconds_to_end - self.hit_before

    def ensure_plugin(self): pass
    def exit_replay(self): pass
    def prepare(self, partial_dir): pass
    def abort(self): pass

    def load(self, path: Path) -> LoadedReplay:
        assert path.read_bytes() == b"replay"
        self.loads.append(UUID(path.stem).int)
        if self.load_error:
            raise self.load_error
        return LoadedReplay((SCORER,), self.goals, 9000, 30.0, 3.0)

    def seek(self, frame: int) -> float:
        return frame / 10

    def view(self, player): self.view_of = player.name
    def director(self): self.view_of = "director"
    def boost_log(self) -> str: return f"unix_seconds,{SCORER.key}\n{STOPPED_AT - 1},33\n"
    def cars_log(self) -> str: return "cars"

    def record_segment(self, rocket_league, obs, segment, goal_frame, show, settings) -> Clip:
        show()
        match = self.loads[-1]
        self.fail(match, goal_frame, self.view_of)
        self.recorded.append((match, goal_frame, self.view_of))
        video = self.partial_dir / "recording.mp4"
        video.write_bytes(f"{match}-{goal_frame}-{self.view_of}-{len(self.recorded)}".encode())
        self.segments[match, goal_frame, self.view_of] = segment
        after = segment.video_seconds(goal_frame / 10, segment.end)
        return Clip(video, 30, FrameTime(FrameTimeStatus.OK, round(-after - 0.5, 4)), 0.5, (FrameTick(STOPPED_AT - 30, 1),),
                    STOPPED_AT, FrameStats(1, 0, 1, 0), (240.0,))


class FakeSession:
    def __init__(self):
        self.statuses: dict[str, HTTPStatus] = {}


@pytest.fixture
def renders(tmp_path) -> Path:
    (tmp_path / ".partial").mkdir()
    return tmp_path


@pytest.fixture
def game(renders, monkeypatch) -> FakeGame:
    game = FakeGame(renders / ".partial")

    def download(session, url, path):
        if url in session.statuses:
            response = requests.Response()
            response.status_code = session.statuses[url]
            response.reason = session.statuses[url].phrase
            raise requests.HTTPError(response=response)
        path.write_bytes(b"replay")

    monkeypatch.setattr(render_top, "download_file", download)
    monkeypatch.setattr(render_top, "record_segment", game.record_segment)
    monkeypatch.setattr(render_top, "check_free_space", lambda folder, needed_gb: None)
    monkeypatch.setattr(render_top, "kickoff_time", lambda *_: None)
    monkeypatch.setattr(render_top, "scorer_hit", game.scorer_hit)
    return game


def recorder(tops: FakeTops, game: FakeGame, renders: Path, session: FakeSession | None = None) -> TopRecorder:
    return TopRecorder(tops, session or FakeSession(), game, game, renders, SETTINGS)


def both(*goals: TopGoal) -> set:
    return {(each.event.id, view) for each in goals for view in ClipView}


def test_a_top_gets_both_clips_of_each_goal_and_loads_each_replay_once(renders, game):
    goals = [goal(match, order) for order in range(5, 0, -1) for match in range(1, 5)]
    tops = FakeTops(*goals, goal(9), goal_count=20)

    top = recorder(tops, game, renders).record()

    assert top.complete and set(tops.saved) == both(*goals) and len(tops.saved) == 40
    assert game.loads == [1, 2, 3, 4]
    assert game.recorded[:4] == [(1, 100, "tom"), (1, 100, "director"), (1, 200, "tom"), (1, 200, "director")]
    assert all((renders / name).is_file() for clip in tops.saved.values() for name in (clip.video, clip.boost) if name)
    assert list((renders / ".partial").iterdir()) == []


def test_each_clip_keeps_its_file_its_boost_and_what_to_show(renders, game):
    tops = FakeTops(goal(1), goal_count=1)

    recorder(tops, game, renders).record()

    clip, replay = tops.saved[101, PLAYER], tops.saved[101, REPLAY]
    assert (clip.video, clip.boost) == ("top1-101-player.mp4", "top1-101-player.boost.csv")
    # The goal is at 10 s of the clock, and the replay starts at 3.
    assert (clip.start_to_end, clip.goal_to_end, clip.stop_to_end) == (-10.4, -3.4, -0.5)
    assert clip.hit_to_end == pytest.approx(-6.4)
    assert (renders / clip.boost).read_text() == "seconds_to_end,tom\n-1.0000,33\n"
    assert (replay.video, replay.boost) == ("top1-101-replay.mp4", None)
    # 7 s of play before the goal, 2.25 of them at half speed, then 2.9 s, 0.75 of them at half speed.
    assert (replay.start_to_end, replay.goal_to_end, replay.stop_to_end) == (-13.4, -4.15, -0.5)
    assert replay.hit_to_end is None


def test_the_replay_is_planned_from_the_hit_in_the_scorer_s_clip(renders, game):
    tops = FakeTops(goal(1, 3), goal_count=1)

    recorder(tops, game, renders).record()

    assert game.hits_asked == [(SCORER.key, 300, 200)]
    assert game.segments[1, 300, "director"] == Segment(11, 32.9, ((26.25, 27.75), (29.25, 30.75)))


def test_a_run_that_only_lacks_the_replay_knows_the_hit(renders, game):
    tops = FakeTops(goal(1, 3), goal_count=1)
    recorder(tops, game, renders).record()
    before = game.segments.pop((1, 300, "director"))
    (renders / "top1-103-replay.mp4").unlink()
    game.hits_asked = []

    recorder(tops, game, renders).record()

    assert game.segments[1, 300, "director"] == before and not game.hits_asked


def test_a_goal_whose_hit_the_game_missed_is_kept(renders, game, capsys):
    game.hit_before = None
    tops = FakeTops(goal(1, 3), goal_count=1)

    assert recorder(tops, game, renders).record().complete

    assert tops.saved[103, PLAYER].hit_to_end is None and not tops.attempts and not tops.dropped
    assert game.segments[1, 300, "director"] == Segment(14, 32.9, ((29.25, 30.75),))
    assert "Hit:      not found for goal 3 of match" in capsys.readouterr().out


def test_a_stopped_run_goes_on_with_only_what_is_missing(renders, game):
    tops = FakeTops(goal(1), goal(1, 2), goal(2), goal_count=3)

    def lose_focus(match, frame, view):
        if (match, frame, view) == (1, 200, "director"):
            raise SetupError("Rocket League lost focus")

    game.fail = lose_focus
    with pytest.raises(SetupError):
        recorder(tops, game, renders).record()
    assert set(tops.saved) == {(101, PLAYER), (101, REPLAY), (102, PLAYER)}
    assert (tops.dropped, tops.attempts) == ({}, {})
    first = {path.name: path.read_bytes() for path in renders.glob("*.mp4")}

    game.fail, game.recorded = lambda *_: None, []
    recorder(tops, game, renders).record()

    assert game.recorded == [(1, 200, "director"), (2, 100, "tom"), (2, 100, "director")]
    assert {name: (renders / name).read_bytes() for name in first} == first


@pytest.mark.parametrize("name, view", [("top1-101-player.mp4", "tom"), ("top1-101-player.boost.csv", "tom"),
                                        ("top1-101-replay.mp4", "director")])
def test_a_clip_whose_file_is_gone_is_recorded_again(renders, game, name, view):
    tops = FakeTops(goal(1), goal_count=1)
    recorder(tops, game, renders).record()
    (renders / name).unlink()
    game.recorded = []

    recorder(tops, game, renders).record()

    assert game.recorded == [(1, 100, view)] and (renders / name).is_file()


def test_a_replay_that_is_gone_drops_every_goal_of_its_match_and_others_take_their_places(renders, game):
    session = FakeSession()
    session.statuses["https://example/1"] = HTTPStatus.NOT_FOUND
    kept = goal(2), goal(3)
    tops = FakeTops(goal(1), kept[0], goal(1, 2), kept[1], goal_count=2)

    assert recorder(tops, game, renders, session).record().complete

    assert tops.dropped == dict.fromkeys((101, 102), "Its replay is gone: HTTP 404 Not Found")
    assert set(tops.saved) == both(*kept)


@pytest.mark.parametrize("status", [HTTPStatus.UNAUTHORIZED, HTTPStatus.TOO_MANY_REQUESTS])
def test_any_other_answer_of_ballchasing_ends_the_run_and_drops_nothing(renders, game, status):
    session = FakeSession()
    session.statuses["https://example/1"] = status
    tops = FakeTops(goal(1), goal_count=1)

    with pytest.raises(requests.HTTPError):
        recorder(tops, game, renders, session).record()

    assert (tops.dropped, tops.attempts, tops.saved) == ({}, {}, {})


def test_a_corrupted_replay_drops_every_goal_of_its_match(renders, game):
    game.load_error = ReplayRejected("Rocket League reports the replay file as corrupted.")
    tops = FakeTops(goal(1), goal(1, 2), goal_count=2)

    top = recorder(tops, game, renders).record()

    assert set(tops.dropped) == {101, 102} and top.missing == 2 and len(game.loads) == 1


def test_a_goal_that_keeps_failing_is_dropped_and_its_match_s_others_are_recorded(renders, game):
    def stuck(match, frame, view):
        if (match, frame) == (1, 100):
            raise ReplayFailed("Replay playback is stuck.")

    game.fail = stuck
    tops = FakeTops(goal(1), goal(1, 2), goal(2), goal_count=2)

    recorder(tops, game, renders).record()

    assert tops.dropped == {101: "Recording failed after 3 attempts: Replay playback is stuck."}
    assert tops.attempts == {101: 3}
    assert set(tops.saved) == both(goal(1, 2), goal(2))


def test_a_replay_that_does_not_load_counts_for_all_its_goals(renders, game):
    game.load_error = ReplayFailed("The replay did not start.")
    tops = FakeTops(goal(1), goal(1, 2), goal_count=2)

    recorder(tops, game, renders).record()

    assert tops.attempts == {101: 3, 102: 3} and len(game.loads) == 3 and set(tops.dropped) == {101, 102}


@pytest.mark.parametrize("wrong, reason", [
    (goal(1, 2, frame=250), "The replay has no goal 2 at frame 250."),
    (goal(1, 21), "The replay has no goal 21 at frame 2100."),
    (goal(1, 2, scorer=ReplayPlayer("Steam|9|0", "ann", "blue", "steam", "9", "")), "Its scorer, ann"),
])
def test_a_goal_the_replay_does_not_have_as_saved_is_dropped_at_once(renders, game, wrong, reason):
    tops = FakeTops(goal(1), wrong, goal(1, 3), goal_count=2)

    recorder(tops, game, renders).record()

    assert list(tops.dropped) == [wrong.event.id] and tops.dropped[wrong.event.id].startswith(reason)
    assert set(tops.saved) == both(goal(1), goal(1, 3)) and not tops.attempts


def test_a_goal_whose_clips_the_editor_could_never_use_gives_its_place_to_the_next_one(renders, game):
    tops = FakeTops(goal(1), goal(2), goal(3), goal_count=2)
    recorder(tops, game, renders).record()
    # What the editor does with a clip it can't use, up to the goal's last try.
    tops.attempts[101] = SETTINGS.renderer.max_attempts
    del tops.saved[101, REPLAY]
    game.recorded = []

    recorder(tops, game, renders).record()

    assert tops.dropped == {101: "None of its 3 recordings could be used."}
    assert game.recorded == [(3, 100, "tom"), (3, 100, "director")]


def test_the_job_gives_up_once_too_many_recordings_failed_for_good(renders, game):
    """A replay that never loads counts once, whatever its goals."""
    game.load_error = ReplayFailed("The replay did not start.")
    tops = FakeTops(goal(1), goal(1, 2), *(goal(match) for match in range(2, 9)), goal_count=2)

    with pytest.raises(TooManyFailures, match="^3 recordings failed for good"):
        recorder(tops, game, renders).record()

    assert set(tops.dropped) == {101, 102, 201, 301}


def test_replays_that_are_gone_never_make_the_job_give_up(renders, game):
    session = FakeSession()
    session.statuses |= {f"https://example/{match}": HTTPStatus.NOT_FOUND for match in range(1, 6)}
    tops = FakeTops(*(goal(match) for match in range(1, 7)), goal_count=1)

    assert recorder(tops, game, renders, session).record().complete

    assert len(tops.dropped) == 5


def test_the_free_space_asked_for_follows_the_clips_left(renders, game):
    job = recorder(FakeTops(*(goal(match) for match in range(20)), goal_count=20), game, renders)
    pending = job.pending(job.next_top())

    assert job.needed_gb(pending) == pytest.approx(33.9, abs=0.1)
    assert job.needed_gb(pending[:2]) == SETTINGS.renderer.min_free_disk_gb


def test_without_a_top_due_neither_the_game_nor_obs_is_used(renders, monkeypatch, capsys):
    monkeypatch.setenv("RENDERS_HOST_DIR", str(renders))
    monkeypatch.setenv("BALLCHASING_API_TOKEN", "token")
    monkeypatch.setenv("POSTGRES_HOST_PORT", "5432")
    monkeypatch.setenv(RendererJobSettings.ENV, SETTINGS.model_dump_json())
    monkeypatch.setattr("sys.argv", ["render_top.py"])
    tops = SimpleNamespace(next_top=lambda count, pick_from, listed: None, count_usable_goals=lambda: 7,
                           __enter__=None, __exit__=None)

    class Opened:
        def __enter__(self): return tops
        def __exit__(self, *_): pass

    monkeypatch.setattr(render_top.TopRepository, "from_env", Opened)
    monkeypatch.setattr(render_top, "obs_recorder", lambda _: pytest.fail("OBS was used"))

    render_top.main()

    assert capsys.readouterr().out == "No top is due: 7 of 80 goals wait for one.\n"
