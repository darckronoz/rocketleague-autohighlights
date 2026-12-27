"""Record the next downloaded match from the view of the player its video is about, and mark the match as rendered.

Runs with Windows Python: it drives Rocket League (BakkesMod rcon) and OBS, which only listen on the Windows localhost.
"""

import json
import shutil
import sys
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import websocket
from obsws_python.error import OBSSDKError

from autohighlights_common.highlights import GoalCapture, GoalScore, ReplayPlayer, ScorerMatch
from autohighlights_common.jobs import (
    ORCHESTRATOR_HINT,
    JobExit,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    require_env,
    use_published_db,
)
from autohighlights_common.matches import Match, MatchFolder, MatchPlayer, MatchStatus, ProPlayer
from autohighlights_common.repository import MatchRepository
from autohighlights_common.settings import RendererJobSettings, RendererSettings

import game_window
from bakkesmod import PLUGIN_VERSION, LoadedReplay, RocketLeague
from boost import BOOST_SUFFIX, video_boost_csv
from errors import CaptureProblem, ReplayFailed, ReplayRejected, SetupError
from events import EVENTS_SUFFIX, Attempt, Capture, capture_goals, events_document, goal_capture
from goal_shot import score_goals
from obs import FrameStats, ObsRecorder
from players import match_players, require_player
from pov import POV_SUFFIX, video_pov_csv
from segments import playback_check

PARTIAL_DIR_NAME = ".partial"
VIDEO_SUFFIX = ".mp4"
# Below this share of the recording fps, the game drew too few frames and OBS had to repeat some.
GAME_FPS_TOLERANCE = 0.95


@dataclass(frozen=True)
class Render:
    player: ProPlayer
    players: tuple[MatchPlayer, ...]
    video: Path
    boost: Path
    pov: Path
    events: Path
    seconds: float
    frames: FrameStats
    game_fps: tuple[float, ...]
    capture: Capture
    # The capture as the DB saves it.
    goals: GoalCapture


def check_free_space(folder: Path, needed_gb: float) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed_gb * 1024**3:
        exit_job(JobExit.SETUP, f"Only {free / 1024**3:.1f} GB free in {folder}. "
                                f"The renderer needs {needed_gb:.0f} GB.")


def clear_folder(folder: Path) -> None:
    for path in folder.iterdir():
        if path.is_file():
            path.unlink()


@contextmanager
def exit_on_setup_error() -> Iterator[None]:
    """Turn a game, BakkesMod or OBS that is not ready into a one-line message and the NEEDS_USER exit code: someone
    at the PC has to fix it before the match can render."""
    try:
        yield
    except SetupError as error:
        exit_job(JobExit.NEEDS_USER, str(error))
    except OBSSDKError as error:
        exit_job(JobExit.NEEDS_USER, f"OBS request failed: {error}")
    except (websocket.WebSocketException, ConnectionError) as error:
        exit_job(JobExit.NEEDS_USER, f"Lost the connection to OBS or BakkesMod: {error}")


def ballchasing_goals(match: Match) -> int | None:
    """How many goals ballchasing counts for the video's player in the match, if it has their stats."""
    return match.player_stats.goals if match.player_stats else None


def events_json(attempt: Attempt, recorded: ReplayPlayer, capture: Capture, match: Match) -> str:
    return json.dumps(events_document(attempt, recorded, capture, ballchasing_goals(match)), ensure_ascii=False,
                      indent=2)


def goal_scores(capture: Capture, attempt: Attempt, rocket_league: RocketLeague,
                min_aerial_height: float) -> dict[int, GoalScore | CaptureProblem]:
    """The score of each goal of the capture, or why it has none, by its order. Never raises: whatever goes wrong with
    the scores, the goals are fine, so an unexpected error only leaves them without points, with its traceback on
    stderr."""
    if not capture.goals:
        return {}
    try:
        return score_goals(capture.goals, rocket_league.cars_log(), attempt.stopped_at, min_aerial_height)
    except SetupError as error:
        problem = CaptureProblem(str(error))
    except Exception as error:
        traceback.print_exc()
        problem = CaptureProblem(f"Scoring the goals failed unexpectedly: {error!r}")
    return {event.order: problem for event in capture.goals}


def goal_events(match: Match, replay: LoadedReplay, recorded: ReplayPlayer, attempt: Attempt,
                rocket_league: RocketLeague, min_aerial_height: float) -> tuple[Capture, str, GoalCapture]:
    """The replay's goals, credited and timed on the video, the events file that saves them, and the capture as the DB
    saves it, with each goal's score. Never raises: whatever goes wrong with them, the render is fine and the full video
    goes on, so an unexpected error only becomes the capture's problem, with its traceback on stderr."""
    try:
        capture = capture_goals(replay.goals, replay.players, recorded, rocket_league.frames_log(), attempt.token,
                                attempt.stopped_at)
        scores = goal_scores(capture, attempt, rocket_league, min_aerial_height)
        return capture, events_json(attempt, recorded, capture, match), goal_capture(capture, attempt.token, scores)
    except Exception as error:
        traceback.print_exc()
        capture = Capture(problem=f"Capturing the goals failed unexpectedly: {error!r}")
        return capture, events_json(attempt, recorded, capture, match), goal_capture(capture, attempt.token)


def record(match: Match, replay_path: Path, renders_dir: Path, rocket_league: RocketLeague, obs: ObsRecorder,
           settings: RendererSettings) -> Render:
    partial_dir = renders_dir / PARTIAL_DIR_NAME
    rocket_league.ensure_plugin()
    rocket_league.exit_replay()
    obs.prepare(partial_dir)

    replay = rocket_league.load(replay_path)
    player = require_player(match.player, replay.players)
    rocket_league.view(player)
    game_window.focus()
    obs.wait_for_capture()

    frames_before = obs.frame_stats()
    token = uuid4().hex
    obs.start()
    with obs.audio_meter() as audio:
        check = playback_check(audio, settings)
        rocket_league.release(token)
        game_fps = rocket_league.wait_for_end(check, settings.max_replay_seconds)
    seconds = obs.recorded_seconds()
    # The logs are timed back from here, where the video ends.
    stopped_at = time.time()
    recording = obs.stop()
    frames = obs.frame_stats() - frames_before
    # Leaving the replay closes the logs.
    rocket_league.exit_replay()
    attempt = Attempt(match.id, str(match.ballchasing_id), replay_path.name, PLUGIN_VERSION, token,
                      replay.record_fps, replay.num_frames, stopped_at, seconds)
    capture, events, goals = goal_events(match, replay, player, attempt, rocket_league, settings.min_aerial_height)
    partial_boost = partial_dir / f"{match.ballchasing_id}{BOOST_SUFFIX}"
    partial_boost.write_text(video_boost_csv(rocket_league.boost_log(), replay.players, stopped_at), encoding="utf-8")
    partial_pov = partial_dir / f"{match.ballchasing_id}{POV_SUFFIX}"
    partial_pov.write_text(video_pov_csv(rocket_league.pov_log(), stopped_at), encoding="utf-8")
    partial_events = partial_dir / f"{match.ballchasing_id}{EVENTS_SUFFIX}"
    partial_events.write_text(events, encoding="utf-8")

    video = renders_dir / f"{match.ballchasing_id}{VIDEO_SUFFIX}"
    boost = renders_dir / partial_boost.name
    pov = renders_dir / partial_pov.name
    events_file = renders_dir / partial_events.name
    partial_boost.replace(boost)
    partial_pov.replace(pov)
    partial_events.replace(events_file)
    recording.replace(video)
    players = match_players(replay.players, player, match.stats.players if match.stats else ())
    return Render(match.player, players, video, boost, pov, events_file, seconds, frames, game_fps, capture, goals)


def obs_recorder(settings: RendererSettings) -> ObsRecorder:
    return ObsRecorder(settings.video_width, settings.video_height, settings.fps)


def render(match: Match, replay_path: Path, renders_dir: Path, settings: RendererSettings) -> Render:
    """Record the match's replay. Whatever happens, OBS stops, partial files go and the game leaves the replay."""
    rocket_league = RocketLeague()
    with obs_recorder(settings) as obs:
        try:
            return record(match, replay_path, renders_dir, rocket_league, obs, settings)
        finally:
            cleanup(obs, rocket_league, renders_dir / PARTIAL_DIR_NAME)


def check_ready(renders_dir: Path, partial_dir: Path, settings: RendererSettings) -> None:
    """Make sure a render could start: enough free space, the DB, BakkesMod rcon, the AutoHighlights plugin's version
    in Rocket League, and OBS ready to record the game, which switches OBS to the renderer's profile and scene as a
    render does. Deletes no file and loads no replay."""
    check_free_space(renders_dir, settings.min_free_disk_gb)
    MatchRepository.check_connection()
    rocket_league = RocketLeague()
    rocket_league.check_rcon()
    rocket_league.ensure_plugin()
    with obs_recorder(settings) as obs:
        obs.prepare(partial_dir)
    print("Ready:    the DB accepts the settings, the disk has room, and Rocket League with the AutoHighlights plugin "
          "and OBS are ready to record.")


def cleanup(obs: ObsRecorder, rocket_league: RocketLeague, partial_dir: Path) -> None:
    """Best effort: a failure here is reported but must not hide the error that ended the render."""
    steps = (
        ("stop the OBS recording", obs.abort),
        ("delete partial recordings", lambda: clear_folder(partial_dir)),
        ("leave the replay", rocket_league.exit_replay),
    )
    for description, step in steps:
        try:
            step()
        except Exception as error:
            print(f"Warning:  could not {description}: {error}", file=sys.stderr)


def main() -> None:
    check = parse_job_arguments(__doc__).check
    # The orchestrator runs it with its own environment: the renderer's settings and folders from settings.toml, the DB
    # connection from the .env file, and the DB's published port.
    settings = RendererJobSettings.from_env().renderer
    use_published_db()
    replays_dir = Path(require_env("REPLAYS_HOST_DIR", ORCHESTRATOR_HINT))
    renders_dir = Path(require_env("RENDERS_HOST_DIR", ORCHESTRATOR_HINT))

    with exit_on_error(), exit_on_setup_error():
        partial_dir = renders_dir / PARTIAL_DIR_NAME
        partial_dir.mkdir(parents=True, exist_ok=True)
        if check:
            check_ready(renders_dir, partial_dir, settings)
            return
        clear_folder(partial_dir)
        check_free_space(renders_dir, settings.min_free_disk_gb)

        with MatchRepository.from_env() as matches, matches.claim_next(MatchStatus.DOWNLOADED) as match:
            if match is None:
                print("No downloaded matches to render.")
                return

            replay_path = replays_dir / f"{match.ballchasing_id}.replay"
            if not replay_path.is_file():
                exit_job(JobExit.SETUP, f"Replay file not found: {replay_path}. Check folders.replays in "
                                        f"settings.toml, or set match {match.id} back to 'ready' to download it "
                                        "again.")
            failure = None
            started = time.monotonic()
            try:
                result = render(match, replay_path, renders_dir, settings)
            except ReplayRejected as error:
                failure = f"Render rejected: {error}"
                matches.mark_match_failed(match, failure)
            except ReplayFailed as error:
                attempts = matches.add_render_attempt(match.id)
                failure = f"Render attempt {attempts} of {settings.max_attempts} failed: {error}"
                if attempts >= settings.max_attempts:
                    matches.mark_match_failed(match, f"Render failed after {attempts} attempts: {error}")
            else:
                renders = [result.video.name, result.boost.name, result.pov.name, result.events.name]
                matches.add_match_files(match.id, MatchFolder.RENDERS, renders)
                goals_problem = matches.mark_rendered(match.id, result.players, result.goals)

        if failure:
            sys.exit(f"Match {match.ballchasing_id}: {failure}")
        print(f"Match:    {match.ballchasing_id}")
        print(f"Player:   {result.player.describe()}")
        print(f"Video:    {result.video} ({result.video.stat().st_size:,} bytes)")
        print(f"Boost:    {result.boost}")
        print(f"POV log:  {result.pov}")
        print(f"Events:   {result.events}")
        print(f"Length:   {result.seconds:.0f} s")
        print(f"Skipped:  {result.frames.render_skipped} of {result.frames.rendered} rendered frames, "
              f"{result.frames.encode_skipped} of {result.frames.encoded} encoded frames")
        print_game_fps(result.game_fps, settings.fps)
        print_capture(result.capture, ballchasing_goals(match))
        print_scores(result.goals)
        if goals_problem != result.capture.problem:
            print(f"Warning:  {goals_problem} This match gives no shorts; the full video goes on.")
        print(f"Run time: {time.monotonic() - started:.0f} s")


def print_game_fps(game_fps: tuple[float, ...], fps: int) -> None:
    if not game_fps:
        return
    print(f"Game fps: {sum(game_fps) / len(game_fps):.0f} average, {min(game_fps):.0f} lowest")
    if min(game_fps) < fps * GAME_FPS_TOLERANCE:
        print(f"Warning:  Rocket League drew fewer than the {fps} fps OBS records, so the video repeats frames. "
              "Raise its frame rate cap.")


def print_capture(capture: Capture, ballchasing_goals: int | None) -> None:
    if not capture.complete:
        print(f"Warning:  goal capture: {capture.problem} This match gives no shorts; the full video goes on.")
        return
    print(f"Goals:    {len(capture.goals)}, {capture.recorded_player_goals} by the recorded player")
    for event in capture.goals:
        goal, shown = event.goal, event.time
        credit = ("recorded player" if event.by_recorded_player
                  else None if event.scorer.match == ScorerMatch.RESOLVED else f"not credited: {event.scorer.match}")
        when = (f"{-shown.seconds_to_end:.3f} s before the end" if shown.seconds_to_end is not None
                else f"{shown.status}: {shown.reason}")
        print(f"  {event.order}:      {goal.player_name} ({goal.team}{f', {credit}' if credit else ''}), "
              f"frame {goal.frame}, {when}")
    if ballchasing_goals is not None and ballchasing_goals != capture.recorded_player_goals:
        print(f"Warning:  ballchasing counts {ballchasing_goals} goals for the recorded player, the replay "
              f"{capture.recorded_player_goals}.")


def print_scores(goals: GoalCapture) -> None:
    for event in goals.events:
        if score := event.score:
            print(f"Points:   goal {event.order}, {score.points} ({score.surface}, {score.height:.0f} high, "
                  f"{score.resets} resets)")
        else:
            print(f"Warning:  goal {event.order} has no points and can't be in a top: {event.score_problem}")


if __name__ == "__main__":
    main()
