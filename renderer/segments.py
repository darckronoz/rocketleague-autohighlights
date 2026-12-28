"""Record only a part of a replay, such as a goal, without playing the rest of it."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from autohighlights_common.settings import RendererSettings

import game_window
from bakkesmod import RocketLeague
from errors import SetupError
from obs import AudioMeter, FrameStats, ObsRecorder
from video_log import FrameTick, FrameTime, frame_time, read_frame_log

# How much longer than it should a segment may take to play before it counts as stuck.
SEGMENT_MARGIN_SECONDS = 30
NORMAL_SPEED = 1.0
SLOW_SPEED = 0.5


@dataclass(frozen=True)
class Segment:
    """A part of a replay, in seconds of the replay's clock. It plays at normal speed, but for its `slow` parts, each
    from a time to a later one, in order and apart from each other."""

    start: float
    end: float
    slow: tuple[tuple[float, float], ...] = ()

    def video_seconds(self, start: float, end: float) -> float:
        """How long the play between two times lasts in the video."""
        slow = sum(max(min(end, slow_end) - max(start, slow_start), 0.0) for slow_start, slow_end in self.slow)
        return end - start - slow + slow / SLOW_SPEED

    @property
    def max_seconds(self) -> float:
        return self.video_seconds(self.start, self.end) + SEGMENT_MARGIN_SECONDS

    def speeds_from(self, seconds: float) -> tuple[float, list[tuple[float, float]]]:
        """The speed at a time, and each later change of it: when, and the speed from then on."""
        speed, later = NORMAL_SPEED, []
        for slow_start, slow_end in self.slow:
            for change in ((slow_start, SLOW_SPEED), (slow_end, NORMAL_SPEED)):
                if change[0] <= seconds:
                    speed = change[1]
                else:
                    later.append(change)
        return speed, later


def goal_segment(goal_seconds: float, before: float, after: float, replay_start: float) -> Segment:
    """The part of a replay around a goal at `goal_seconds` of its clock, from `before` seconds before it, or from the
    replay's start if it has less, to `after` seconds after it."""
    return Segment(max(goal_seconds - before, replay_start), goal_seconds + after)


@dataclass(frozen=True)
class Clip:
    video: Path
    # How long OBS reports the video to be.
    seconds: float
    # When the segment's goal shows in the video.
    goal: FrameTime
    # How long the video goes on after the segment's end, with the replay paused.
    still_seconds: float
    # The replay frames shown, and when, and the unix time OBS was asked to stop recording, where the video ends.
    ticks: tuple[FrameTick, ...]
    stopped_at: float
    frames: FrameStats
    game_fps: tuple[float, ...]


def still_seconds(ticks: Sequence[FrameTick], stopped_at: float) -> float:
    """How long the replay had been paused on its last frame at `stopped_at`."""
    last = ticks[-1].frame
    paused_at = next(tick.unix_seconds for tick in ticks if tick.frame == last)
    return round(max(stopped_at - paused_at, 0.0), 4)


def playback_check(audio: AudioMeter, settings: RendererSettings) -> Callable[[], None]:
    """What to call on every poll while recording: it raises SetupError once Rocket League loses focus or OBS gets no
    game sound."""
    started_at = time.monotonic()

    def check() -> None:
        if not game_window.is_focused():
            raise SetupError("Rocket League lost focus while recording, which mutes its sound. "
                             "Leave the PC alone while the renderer records.")
        if not audio.heard and time.monotonic() - started_at > settings.sound_check_seconds:
            raise SetupError(f"OBS got no game sound in the first {settings.sound_check_seconds} s. "
                             "Check Rocket League's master and effects volume.")

    return check


def record_segment(rocket_league: RocketLeague, obs: ObsRecorder, segment: Segment, goal_frame: int,
                   show: Callable[[], None], settings: RendererSettings) -> Clip:
    """Record a segment of the loaded replay, with the goal scored on `goal_frame` in it, and leave the replay paused
    with its logs closed. `show` sets the view. The caller has prepared `obs`."""
    # The jump may land earlier than asked for, so the segment may take longer.
    paused_at = rocket_league.seek_time(segment.start)
    segment = replace(segment, start=min(segment.start, paused_at))
    # A jump resets the game's camera, so the view is set after it.
    show()
    # Set every time: the segment before may have left the replay in slow motion.
    rocket_league.set_speed(*segment.speeds_from(paused_at))
    game_window.focus()
    obs.wait_for_capture()

    token = uuid4().hex
    obs.start()
    # OBS counts the encoded frames of each recording from zero.
    frames_before = obs.frame_stats()
    with obs.audio_meter() as audio:
        check = playback_check(audio, settings)
        rocket_league.release(token, segment.end)
        game_fps = rocket_league.wait_for_pause(check, segment.max_seconds)
    seconds = obs.recorded_seconds()
    # The logs are timed back from here, where the video ends.
    stopped_at = time.time()
    video = obs.stop()
    # Any jump closes the logs.
    rocket_league.seek(goal_frame)
    frames = obs.frame_stats() - frames_before
    ticks = read_frame_log(rocket_league.frames_log(), token, stopped_at)
    return Clip(video, seconds, frame_time(ticks, goal_frame, stopped_at), still_seconds(ticks, stopped_at),
                ticks, stopped_at, frames, game_fps)
