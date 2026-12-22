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

The pick is saved once, even when the video gets no short, so a retry never picks another one. The short is then made
with the settings it was picked with, in folders.shorts: in .partial/<short key>/, checked, moved to
rendered/<short key>/ on the same disk, and only then recorded as rendered. A file found in rendered/ for a short still
waiting to be rendered, left by a job stopped between the move and the DB, counts only once checked again.
"""

import math
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from playwright.sync_api import Error as BrowserError
from pydantic import ValidationError

from autohighlights_common.highlights import (
    CaptureState,
    FrameTimeStatus,
    HighlightRepository,
    MatchGoals,
    ReplayEvent,
    Short,
    ShortLayout,
    ShortMedia,
    ShortPick,
    ShortPlay,
    ShortState,
    SkipReason,
)
from autohighlights_common.jobs import JobExit, counted, exit_job
from autohighlights_common.matches import pov_player_name
from autohighlights_common.media import MediaError, machine_fault
from autohighlights_common.settings import EditorJobSettings, ShortsSettings, describe_errors
from autohighlights_common.videos import Video

from media import Render
from overlays import OverlayRenderer
from shorts_media import PlayCut, ShortCheckFailed, check_short, render_short

# Room left under max_seconds for the sound, whose last AAC frame can run up to 1024 samples (21 ms at 48 kHz) past
# the picture. A fraction, so the frame counts made from it are exact.
LENGTH_MARGIN_SECONDS = Fraction(1, 20)
# In folders.shorts: the shorts being made, and those made and checked, each in a folder named by its key.
PARTIAL_DIR_NAME = ".partial"
RENDERED_DIR_NAME = "rendered"
SHORT_FILE_NAME = "short.mp4"
LABEL_FILE_NAME = "label.png"
LABEL_PAGE = "short_label"
# Why a video gets no short, as the log says it.
SKIP_REASONS = {
    SkipReason.NO_TRUSTWORTHY_GOALS: "no match of the video has its goals captured",
    SkipReason.NO_ELIGIBLE_GOALS: "its player scored no goal timed on the video",
    SkipReason.UNDER_MIN_LENGTH: "its player's goals can't fill shorts.min_seconds",
}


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


def make_short(video: Video, renders: Sequence[Render], highlights: HighlightRepository, shorts_dir: Path,
               settings: EditorJobSettings) -> Short:
    """Pick the video's short unless it is picked already, then make it if it waits to be rendered, and return it as
    saved. `renders` are those of the video's matches, in the video's order, all of one size and frame rate.

    A short that can't be made, through its own fault, is recorded as failed, and the job goes on. A temporary error
    counts a try and exits with TEMPORARY, so the orchestrator tries again after a wait, unless it was the last of
    shorts.max_attempts tries: then the short is failed, and the job goes on. A fault of the machine, such as a full
    disk, exits without counting a try."""
    short = highlights.short_of(video.id)
    if short is None:
        short = pick(video, renders, highlights, settings.shorts)
    elif short.state != ShortState.PENDING_RENDER:
        print(f"Short:    already {short.state}")
    if short.state == ShortState.PENDING_RENDER:
        render_pending(short, video, renders, highlights, shorts_dir, settings)
        short = highlights.short_of(video.id)
    return short


def pick(video: Video, renders: Sequence[Render], highlights: HighlightRepository,
         settings: ShortsSettings) -> Short:
    """Pick the plays of the video's short, or why it gets none, and save the pick."""
    goals = highlights.match_goals([match.id for match in video.matches])
    for match, match_goals in zip(video.matches, goals):
        if match_goals.state != CaptureState.COMPLETE:
            why = match_goals.problem or "it was rendered before the renderer captured goals."
            print(f"Short:    match {match.ballchasing_id} gives no plays: {why}")
    seconds = {render.match.id: render.info.seconds for render in renders}
    chosen = pick_plays([MatchSource(seconds[each.match_id], each) for each in goals], settings,
                        short_fps(renders[0].info.fps, settings))
    short = highlights.save_pick(video.id, chosen, settings)
    if short.skip_reason:
        print(f"Short:    none, as {SKIP_REASONS[short.skip_reason]}")
    else:
        matches = len({play.match_id for play in short.plays})
        print(f"Short:    {counted(len(short.plays), 'play')} of {counted(matches, 'match', 'matches')}")
    return short


def render_pending(short: Short, video: Video, renders: Sequence[Render], highlights: HighlightRepository,
                   shorts_dir: Path, settings: EditorJobSettings) -> None:
    """Make the short that waits to be rendered, or record why it can't be."""
    try:
        picked_with = ShortsSettings.model_validate(short.settings)
    except ValidationError as error:
        problems = "; ".join(describe_errors(error))
        fail(highlights, short, f"The settings it was picked with no longer apply: {problems}.")
        return
    paths = {render.match.id: render.video for render in renders}
    if gone := sorted({play.match_id for play in short.plays} - paths.keys()):
        fail(highlights, short, f"Matches {gone} left the video before it was rendered.")
        return
    if rerendered := highlights.rerendered_matches(short.id):
        fail(highlights, short, f"Matches {rerendered} were rendered again since its plays were picked.")
        return

    fps = short_fps(renders[0].info.fps, picked_with)
    cuts = [play_cut(play, paths[play.match_id], fps) for play in short.plays]
    frames = sum(cut.frames for cut in cuts)
    rendered = shorts_dir / RENDERED_DIR_NAME / short.key
    video_path = f"{RENDERED_DIR_NAME}/{short.key}/{SHORT_FILE_NAME}"
    if media := recovered(rendered / SHORT_FILE_NAME, frames, fps, picked_with):
        highlights.mark_short_rendered(short.id, video_path, media)
        print(f"Short:    {rendered / SHORT_FILE_NAME}, made before the job stopped, checked and kept")
        return

    work = shorts_dir / PARTIAL_DIR_NAME / short.key
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(rendered, ignore_errors=True)
    work.mkdir(parents=True)
    started = time.monotonic()
    try:
        label = draw_label(video, work, settings, picked_with)
        render_short(cuts, label, work / SHORT_FILE_NAME, fps, picked_with)
        media = check_short(work / SHORT_FILE_NAME, frames, fps, picked_with)
        if label:
            label.unlink()
        rendered.parent.mkdir(parents=True, exist_ok=True)
        work.replace(rendered)
    except BrowserError as error:
        retry_later(highlights, short, f"Headless Chromium could not draw its label: {error}", picked_with)
        return
    except MediaError as error:
        fault = machine_fault(error)
        if fault == JobExit.TEMPORARY:
            retry_later(highlights, short, str(error), picked_with)
        elif fault is not None:
            exit_job(fault, str(error))
        else:
            fail(highlights, short, f"Making it failed: {error}")
        return
    except ShortCheckFailed as error:
        fail(highlights, short, str(error))
        return
    finally:
        shutil.rmtree(work, ignore_errors=True)
    highlights.mark_short_rendered(short.id, video_path, media)
    print(f"Short:    saved {rendered / SHORT_FILE_NAME} ({media.size_bytes:,} bytes, {media.duration_seconds:.1f} s) "
          f"in {time.monotonic() - started:.0f} s")


def play_cut(play: ShortPlay, render: Path, fps: Fraction) -> PlayCut:
    """The play as frames of the short's grid, which its start and end are on."""
    start = round(play.start_seconds * fps)
    return PlayCut(render, start, round(play.end_seconds * fps) - start)


def recovered(path: Path, frames: int, fps: Fraction, settings: ShortsSettings) -> ShortMedia | None:
    """The short a stopped job left at `path`, once checked, or None if there is none or it isn't as made."""
    if not path.is_file():
        return None
    try:
        return check_short(path, frames, fps, settings)
    except (ShortCheckFailed, MediaError) as error:
        print(f"Short:    {path}, left by a stopped job, is made again, as it isn't as made: {error}")
        return None


def draw_label(video: Video, folder: Path, settings: EditorJobSettings, picked_with: ShortsSettings) -> Path | None:
    """Draw the short's label in `folder`, or return None if its text is empty."""
    text = picked_with.label.replace("{name}", pov_name(video))
    if not text.strip():
        return None
    query = [("text", text), ("top", str(picked_with.safe_top_percent)), ("side", str(picked_with.safe_side_percent))]
    with OverlayRenderer(settings.channel.language, settings.editor.texts) as overlays:
        return overlays.render_image(LABEL_PAGE, query, picked_with.width, picked_with.height,
                                     folder / LABEL_FILE_NAME)


def pov_name(video: Video) -> str:
    """The player's name as the game shows it in the video's first match, as the titles use it, with runs of spaces
    squeezed."""
    name = pov_player_name(video.matches[0].players)
    return " ".join((video.player.name if name is None else name).split())


def fail(highlights: HighlightRepository, short: Short, error: str) -> None:
    highlights.mark_render_failed(short.id, error)
    print(f"Warning:  the short failed: {error} The full video goes on.")


def retry_later(highlights: HighlightRepository, short: Short, error: str, picked_with: ShortsSettings) -> None:
    """Count the try, which hit a temporary error, and exit so the orchestrator tries again after a wait, or, if it was
    the last try, record that the short failed."""
    tries = short.attempts + 1
    if tries >= picked_with.max_attempts:
        fail(highlights, short, f"Gave up after {counted(tries, 'try', 'tries')}. The last one: {error}")
        return
    highlights.record_render_retry(short.id, error)
    exit_job(JobExit.TEMPORARY, f"The short's try {tries} of {picked_with.max_attempts} failed: {error}")
