"""Record the clips of the "Top 20 goals" video in progress, or of the next one if it is due: for each goal, one from
its scorer's view and its slow-motion replay. The clips already recorded are kept, so a stopped run goes on where it
was.

Runs with Windows Python, as render_replay.py does. The matches and videos the goals come from are never changed.
"""

import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

import requests

from autohighlights_common.ballchasing import create_session, download_file, gone, ping
from autohighlights_common.highlights import ReplayPlayer
from autohighlights_common.jobs import (
    ORCHESTRATOR_HINT,
    JobExit,
    counted,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    require_env,
    use_published_db,
)
from autohighlights_common.settings import RendererJobSettings, RendererSettings
from autohighlights_common.tops import ClipView, Top, TopClip, TopGoal, TopRepository, clip_stem

from bakkesmod import LoadedReplay, RocketLeague
from boost import BOOST_SUFFIX, video_boost_csv
from errors import CaptureProblem, ReplayFailed, ReplayRejected
from obs import ObsRecorder
from render_replay import (
    PARTIAL_DIR_NAME,
    VIDEO_SUFFIX,
    check_free_space,
    check_ready,
    cleanup,
    clear_folder,
    exit_on_setup_error,
    obs_recorder,
    print_game_fps,
)
from segments import Clip, record_segment
from top_clips import ClipPlan, clip_seconds, clip_window, kickoff_time, replay_plan, scorer_hit, scorer_plan

# The most a minute of recording takes, in the heaviest arenas.
MAX_GB_PER_MINUTE = 2.0


class TooManyFailures(Exception):
    """As many recordings failed for good as the settings let a run lose. The message says so."""


@dataclass(frozen=True)
class Pending:
    """A goal of the top and the clips it lacks."""

    goal: TopGoal
    views: tuple[ClipView, ...]


class TopRecorder:
    """Records the clips a top lacks, and drops the goals that can't be recorded."""

    def __init__(self, tops: TopRepository, session: requests.Session, rocket_league: RocketLeague, obs: ObsRecorder,
                 renders_dir: Path, settings: RendererJobSettings):
        self._tops = tops
        self._session = session
        self._rocket_league = rocket_league
        self._obs = obs
        self._renders_dir = renders_dir
        self._partial_dir = renders_dir / PARTIAL_DIR_NAME
        self._settings = settings
        # The recordings that failed for good, each of a goal, or of a match whose replay never loaded.
        self._failed = 0

    def next_top(self) -> Top | None:
        top = self._settings.top
        return self._tops.next_top(top.goals, top.goals_to_pick_from, self._settings.scraper.listed_players)

    def record(self) -> Top | None:
        """Record every clip the top lacks, one match at a time, so each replay loads once. A goal dropped on the way
        gives its place to another, whose clips are then recorded too. Returns the top, or None if none is due. Raises
        TooManyFailures once too many recordings failed."""
        while (top := self.next_top()) and (pending := self.pending(top)):
            if self._drop_out_of_tries(top, pending):
                continue
            check_free_space(self._renders_dir, self.needed_gb(pending))
            match_id = pending[0].goal.match_id
            goals = sorted((each for each in pending if each.goal.match_id == match_id),
                           key=lambda each: each.goal.event.order)
            print(f"Top {top.number}:    {counted(len(pending), 'goal')} to record, "
                  f"{len(goals)} in match {goals[0].goal.ballchasing_id}")
            try:
                self._record_match(top, goals)
            finally:
                cleanup(self._obs, self._rocket_league, self._partial_dir)
        return top

    def pending(self, top: Top) -> list[Pending]:
        """The goals with a place that lack a clip, from the best one. A clip whose file is gone is recorded again."""
        clips = self._tops.clips(top.id)

        def recorded(goal: TopGoal, view: ClipView) -> bool:
            clip = clips.get((goal.event.id, view))
            return clip is not None and all((self._renders_dir / name).is_file()
                                            for name in (clip.video, clip.boost) if name)

        pending = [Pending(goal, tuple(view for view in ClipView if not recorded(goal, view))) for goal in top.goals]
        return [each for each in pending if each.views]

    def needed_gb(self, pending: Collection[Pending]) -> float:
        """The free space the clips of `pending` may take, and never less than a render needs."""
        seconds = sum(clip_seconds(view, self._settings.top) for each in pending for view in each.views)
        return max(self._settings.renderer.min_free_disk_gb, seconds / 60 * MAX_GB_PER_MINUTE)

    def _record_match(self, top: Top, goals: Sequence[Pending]) -> None:
        """Record what `goals`, all of one match, lack. A failure ends it: the goals left stay pending."""
        first = goals[0].goal
        replay_path = self._partial_dir / f"{first.ballchasing_id}.replay"
        # The goals a failure counts for: all of them until the replay is loaded.
        at_fault = [each.goal for each in goals]
        try:
            download_file(self._session, first.download_url, replay_path)
            self._rocket_league.ensure_plugin()
            self._rocket_league.exit_replay()
            self._obs.prepare(self._partial_dir)
            replay = self._rocket_league.load(replay_path)
            for each in goals:
                at_fault = [each.goal]
                self._record_goal(top, each, replay)
        except requests.HTTPError as error:
            if not gone(error):
                raise
            self._drop_match(top, first, f"Its replay is gone: HTTP {error.response.status_code} "
                                         f"{error.response.reason}")
        except ReplayRejected as error:
            self._drop_match(top, first, str(error))
            self._add_failed()
        except (ReplayFailed, CaptureProblem) as error:
            # A list, so every goal's try is counted.
            if any([self._count_failure(top, goal, str(error)) for goal in at_fault]):
                self._add_failed()

    def _record_goal(self, top: Top, pending: Pending, replay: LoadedReplay) -> None:
        goal = pending.goal
        scorer = find_scorer(goal, replay)
        if isinstance(scorer, str):
            self._drop(top, goal, scorer)
            self._add_failed()
            return
        goal_seconds = self._rocket_league.seek(goal.event.frame)
        for view in pending.views:
            clip = (self._record_scorer(top, goal, scorer, goal_seconds, replay) if view is ClipView.PLAYER
                    else self._record_replay(top, goal, goal_seconds, replay))
            self._tops.save_clip(goal.event.id, view, clip)

    def _record_scorer(self, top: Top, goal: TopGoal, scorer: ReplayPlayer, goal_seconds: float,
                       replay: LoadedReplay) -> TopClip:
        """Record the goal from its scorer's view, with its boost log, and find their last hit in it."""
        plan = scorer_plan(goal_seconds, replay.start_seconds, self._settings.top)
        clip = self._record(plan, goal, lambda: self._rocket_league.view(scorer))
        cars_log, frame = self._rocket_league.cars_log(), goal.event.frame
        window = clip_window(plan, clip, kickoff_time(cars_log, frame, clip.stopped_at))
        previous = replay.goals.goals[goal.event.order - 2].frame if goal.event.order > 1 else -1
        hit = scorer_hit(cars_log, scorer.key, clip, frame, previous)
        boost = self._renders_dir / f"{clip_stem(top.id, goal.event.id, ClipView.PLAYER)}{BOOST_SUFFIX}"
        boost.write_text(video_boost_csv(self._rocket_league.boost_log(), replay.players, clip.stopped_at),
                         encoding="utf-8")
        video = self._keep(top, goal, ClipView.PLAYER, clip, window)
        if hit is None:
            print(f"Hit:      not found for {describe(goal)}: its replay is slow only around the goal")
        else:
            print(f"Hit:      {clip.goal.seconds_to_end - hit:.2f} s before the goal")
        return TopClip(video, boost.name, *window, hit)

    def _record_replay(self, top: Top, goal: TopGoal, goal_seconds: float, replay: LoadedReplay) -> TopClip:
        """Record the goal's replay, planned from the clip of its scorer's view, which is recorded before it."""
        scorer_clip = self._tops.clips(top.id)[goal.event.id, ClipView.PLAYER]
        plan = replay_plan(goal_seconds, replay.start_seconds, scorer_clip, self._settings.top)
        clip = self._record(plan, goal, self._rocket_league.director)
        window = clip_window(plan, clip)
        return TopClip(self._keep(top, goal, ClipView.REPLAY, clip, window), None, *window)

    def _record(self, plan: ClipPlan, goal: TopGoal, show: Callable[[], None]) -> Clip:
        return record_segment(self._rocket_league, self._obs, plan.segment, goal.event.frame, show,
                              self._settings.renderer)

    def _keep(self, top: Top, goal: TopGoal, view: ClipView, clip: Clip, window: tuple[float, float, float]) -> str:
        """Move the clip's video to its place in folders.renders, and return its name there."""
        video = self._renders_dir / f"{clip_stem(top.id, goal.event.id, view)}{VIDEO_SUFFIX}"
        size = clip.video.stat().st_size
        clip.video.replace(video)
        start, _, stop = window
        print(f"Clip:     {video.name}, {describe(goal)}: {stop - start:.1f} s shown of {clip.seconds:.1f} "
              f"({size:,} bytes), {clip.frames.render_skipped} frames skipped")
        print_game_fps(clip.game_fps, self._settings.renderer.fps)
        return video.name

    def _drop_out_of_tries(self, top: Top, pending: Collection[Pending]) -> bool:
        """Drop the goals of `pending` that used up their tries, as when the editor could use none of their clips.
        Returns whether there were any."""
        limit = self._settings.renderer.max_attempts
        out_of_tries = [each.goal for each in pending if each.goal.render_attempts >= limit]
        for goal in out_of_tries:
            self._drop(top, goal, f"None of its {counted(goal.render_attempts, 'recording')} could be used.")
            self._add_failed()
        return bool(out_of_tries)

    def _add_failed(self) -> None:
        self._failed += 1
        if self._failed >= self._settings.top.max_failed_goals:
            raise TooManyFailures(f"{counted(self._failed, 'recording')} failed for good in this run, as many as "
                                  "top.max_failed_goals allows. Something other than the goals may be at fault: see why "
                                  "above. The clips recorded are kept.")

    def _count_failure(self, top: Top, goal: TopGoal, error: str) -> bool:
        """Count a failed try. Returns whether it was the goal's last one, which drops it."""
        attempts, limit = self._tops.add_render_attempt(goal.event.id), self._settings.renderer.max_attempts
        print(f"Warning:  attempt {attempts} of {limit} failed for {describe(goal)}: {error}")
        if attempts < limit:
            return False
        self._drop(top, goal, f"Recording failed after {counted(attempts, 'attempt')}: {error}")
        return True

    def _drop(self, top: Top, goal: TopGoal, reason: str) -> None:
        self._tops.drop_goal(top.id, goal.event.id, reason)
        print(f"Dropped:  {describe(goal)}: {reason}")

    def _drop_match(self, top: Top, goal: TopGoal, reason: str) -> None:
        dropped = self._tops.drop_match_goals(top.id, goal.match_id, reason)
        print(f"Dropped:  {counted(dropped, 'goal')} of match {goal.ballchasing_id}: {reason}")


def describe(goal: TopGoal) -> str:
    return f"goal {goal.event.order} of match {goal.ballchasing_id}, by {goal.event.scorer_name}"


def find_scorer(goal: TopGoal, replay: LoadedReplay) -> ReplayPlayer | str:
    """The goal's scorer in the loaded replay, or why the goal can't be recorded: it isn't in the replay as it was
    saved. Raises ReplayFailed if the plugin couldn't read the replay's goals."""
    if replay.goals is None:
        raise ReplayFailed("The plugin could not read the replay's goals.")
    event = goal.event
    frames = [each.frame for each in replay.goals.goals]
    if event.order > len(frames) or frames[event.order - 1] != event.frame:
        return f"The replay has no goal {event.order} at frame {event.frame}. Its goals: {frames}"
    scorer = next((player for player in replay.players if player.key == event.scorer.key), None)
    return scorer or f"Its scorer, {event.scorer.describe()}, is not in the replay"


def check_top_ready(session: requests.Session, renders_dir: Path, partial_dir: Path,
                    settings: RendererSettings) -> None:
    """`check_ready`, and make sure ballchasing gives the replays."""
    ping(session)
    check_ready(renders_dir, partial_dir, settings)


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = RendererJobSettings.from_env()
    use_published_db()
    renders_dir = Path(require_env("RENDERS_HOST_DIR", ORCHESTRATOR_HINT))
    session = create_session(require_env("BALLCHASING_API_TOKEN"))

    with exit_on_error(), exit_on_setup_error():
        partial_dir = renders_dir / PARTIAL_DIR_NAME
        partial_dir.mkdir(parents=True, exist_ok=True)
        if check:
            check_top_ready(session, renders_dir, partial_dir, settings.renderer)
            return
        clear_folder(partial_dir)

        started = time.monotonic()
        with TopRepository.from_env() as tops:
            # Without a clip to record, neither the game nor OBS needs to be open.
            top = tops.next_top(settings.top.goals, settings.top.goals_to_pick_from, settings.scraper.listed_players)
            if top is None:
                print(f"No top is due: {tops.count_usable_goals()} of {settings.top.goals_to_pick_from} goals wait for "
                      "one.")
                return
            try:
                with obs_recorder(settings.renderer) as obs:
                    top = TopRecorder(tops, session, RocketLeague(), obs, renders_dir, settings).record()
            except TooManyFailures as error:
                exit_job(JobExit.SETUP, str(error))
    if top.complete:
        print(f"Top {top.number}:    its {counted(top.goal_count, 'goal')} are recorded.")
    else:
        print(f"Top {top.number}:    it waits for {counted(top.missing, 'more goal')}: too few are left to replace "
              "those dropped. The rest are recorded.")
    print(f"Run time: {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
