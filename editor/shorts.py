"""A video's vertical short: which of its player's goals it shows, and where each play starts and ends.

Each play is one goal by the video's player that the renderer credited to them and timed on the video, cut from its
match's render. The plays follow the video's order of matches, then the order the goals were scored in. A play shows
`seconds_before` its goal and `seconds_after` it. It never starts before the previous goal of its match plus
`previous_goal_gap_seconds`, nor before the end of the previous play of its match, and it ends before the next goal of
its match, so no play shows another goal or repeats a moment. A goal next to one whose time is unknown is left out, as
its play could show that one.

The short lasts from `min_seconds` to `max_seconds`. Too short, the build-ups before the goals are lengthened evenly
within those limits, and if it still can't reach `min_seconds`, the video gets no short. Too long, they are shortened
evenly down to `min_build_up_seconds`, then the last plays are left out until it fits.

Every start and end is on the short's frame grid, so the short's length is a whole number of frames, known before it
is made.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from autohighlights_common.highlights import (
    CaptureState,
    FrameTimeStatus,
    MatchGoals,
    ReplayEvent,
    ShortLayout,
    ShortPick,
    ShortPlay,
    SkipReason,
)
from autohighlights_common.settings import ShortsSettings

# Room left under max_seconds for the sound, whose last AAC frame can run up to 1024 samples (21 ms at 48 kHz) past
# the picture. A fraction, so the frame counts made from it are exact.
LENGTH_MARGIN_SECONDS = Fraction(1, 20)


@dataclass(frozen=True)
class MatchSource:
    """A match of the video, as its short sees it: how long its render lasts, and what it gives the shorts."""

    render_seconds: float
    goals: MatchGoals


@dataclass(frozen=True)
class Candidate:
    """A goal that can make a play, with the frames of the short's grid its play may start on, from the earliest to the
    latest, the one it starts on by default, and the one it ends on. Every start is before the goal, and the end after
    it."""

    match_id: int
    event_id: int
    goal_seconds: float
    earliest: int
    default: int
    latest: int
    end: int


def short_fps(render_fps: Fraction, settings: ShortsSettings) -> Fraction:
    """The short's frame rate: the render's, up to `max_fps`."""
    return min(render_fps, Fraction(settings.max_fps))


def pick_plays(sources: Sequence[MatchSource], settings: ShortsSettings, fps: Fraction) -> ShortPick:
    """The plays of the short of a video whose matches are `sources`, in the video's order, at `fps`, or why it gives
    no short."""
    if not any(source.goals.state == CaptureState.COMPLETE for source in sources):
        return ShortPick(skip_reason=SkipReason.NO_TRUSTWORTHY_GOALS)
    candidates = [candidate for source in sources for candidate in match_candidates(source, settings, fps)]
    if not candidates:
        return ShortPick(skip_reason=SkipReason.NO_ELIGIBLE_GOALS)

    shortest = math.ceil(settings.min_seconds * fps)
    longest = math.floor((settings.max_seconds - LENGTH_MARGIN_SECONDS) * fps)
    # Past `longest` even with the shortest build-ups, the last plays are left out until the rest fit. The settings
    # leave room for one play at its shortest.
    while sum(candidate.end - candidate.latest for candidate in candidates) > longest:
        candidates.pop()
    starts = [candidate.default for candidate in candidates]
    frames = sum(candidate.end - start for candidate, start in zip(candidates, starts))
    if frames > longest:
        later = spread([candidate.latest - candidate.default for candidate in candidates], frames - longest)
        starts = [start + shift for start, shift in zip(starts, later)]
    elif frames < shortest:
        room = [candidate.default - candidate.earliest for candidate in candidates]
        if frames + sum(room) < shortest:
            return ShortPick(skip_reason=SkipReason.UNDER_MIN_LENGTH)
        earlier = spread(room, shortest - frames)
        starts = [start - shift for start, shift in zip(starts, earlier)]

    plays = tuple(
        ShortPlay(candidate.match_id, candidate.event_id, float(start / fps), candidate.goal_seconds,
                  float(candidate.end / fps))
        for candidate, start in zip(candidates, starts)
    )
    return ShortPick(plays, ShortLayout.BLURRED_BACKGROUND)


def match_candidates(source: MatchSource, settings: ShortsSettings, fps: Fraction) -> list[Candidate]:
    """The goals of the match that can make a play, in the order they were scored. Its render lasts
    `source.render_seconds`, and each goal is timed back from its end."""
    if source.goals.state != CaptureState.COMPLETE:
        return []
    render_end = Fraction(source.render_seconds)
    last_frame = math.floor(render_end * fps)
    goals = source.goals.goals
    candidates: list[Candidate] = []
    for index, goal in enumerate(goals):
        if not goal.by_recorded_player or goal.time_status != FrameTimeStatus.OK:
            continue
        previous = goals[index - 1] if index else None
        following = goals[index + 1] if index + 1 < len(goals) else None
        if any(other is not None and other.time_status == FrameTimeStatus.UNAVAILABLE
               for other in (previous, following)):
            # The goal next to it is somewhere in the video, but where can't be told, so the play could show it.
            continue
        at = position(goal, render_end)
        earliest = candidates[-1].end if candidates else 0
        if previous is not None and previous.time_status == FrameTimeStatus.OK:
            gap = Fraction(settings.previous_goal_gap_seconds)
            earliest = max(earliest, math.ceil((position(previous, render_end) + gap) * fps))
        before_goal = math.ceil(at * fps) - 1
        end = min(math.floor((at + Fraction(settings.seconds_after)) * fps), last_frame)
        if following is not None and following.time_status == FrameTimeStatus.OK:
            end = min(end, math.floor(position(following, render_end) * fps))
        if earliest > before_goal or end <= at * fps:
            continue
        default = max(earliest, math.ceil((at - Fraction(settings.seconds_before)) * fps))
        latest = max(default, min(before_goal, math.floor((at - Fraction(settings.min_build_up_seconds)) * fps)))
        candidates.append(Candidate(source.goals.match_id, goal.id, float(at), earliest, default, latest, end))
    return candidates


def position(goal: ReplayEvent, render_end: Fraction) -> Fraction:
    """When a goal timed on the video happens, in seconds from the start of its render."""
    return render_end + Fraction(goal.seconds_to_end)


def spread(rooms: Sequence[int], frames: int) -> list[int]:
    """How many of `frames` each play takes, as evenly as their `rooms` allow: the same number each, never more than its
    room, and those left over one each to the first plays with room left. `rooms` must hold `frames` in all."""
    taken = [0] * len(rooms)
    while frames:
        open_plays = [index for index, room in enumerate(rooms) if taken[index] < room]
        share = frames // len(open_plays)
        if share == 0:
            for index in open_plays[:frames]:
                taken[index] += 1
            break
        for index in open_plays:
            take = min(share, rooms[index] - taken[index])
            taken[index] += take
            frames -= take
    return taken
