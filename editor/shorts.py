"""The vertical short of each match of a video: which of its player's goals in that match it shows, and where each play
starts and ends.

Each play is one goal by the video's player that the renderer credited to them and timed on the match's render, cut
from that render, in the order the goals were scored. A play shows `seconds_before` its goal and `seconds_after` it. It
never starts before the previous goal plus `previous_goal_gap_seconds`, nor before the end of the previous play, and it
ends before the next goal, so no play shows another goal or repeats a moment. A goal next to one whose time is unknown
is left out, as its play could show that one.

The short lasts from `min_seconds` to `max_seconds`. Too short, the build-ups before the goals are lengthened evenly
within those limits, and if it still can't reach `min_seconds`, the match gets no short. Too long, they are shortened
evenly down to `min_build_up_seconds`, then the last plays are left out until it fits.

Every start and end is on the short's frame grid, so the short's length is a whole number of frames, known before it
is made.

The shorts of a video are picked and made in the video's order of matches. Each pick is saved once, even when the match
gets no short, so a retry never picks another one. The short is then made with the settings it was picked with, in
folders.shorts: in .partial/<short key>/, checked, moved to rendered/<short key>/ on the same disk, and only then
recorded as rendered. A file found in rendered/ for a short still waiting to be rendered, left by a job stopped between
the move and the DB, counts only once checked again.
"""

import math
import shutil
import time
from collections.abc import Mapping, Sequence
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
from autohighlights_common.matches import Account, Match, pov_player_name, shown_name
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
# Why a match gets no short, as the log says it.
SKIP_REASONS = {
    SkipReason.NO_TRUSTWORTHY_GOALS: "its goals weren't captured",
    SkipReason.NO_ELIGIBLE_GOALS: "its player scored no goal timed on its render",
    SkipReason.UNDER_MIN_LENGTH: "its player's goals can't fill shorts.min_seconds",
}
# Where the log's values start, after labels such as "Short 1:".
LOG_COLUMN = 10


@dataclass(frozen=True)
class MatchSource:
    """A match, as its short sees it: how long its render lasts, and what it gives the shorts."""

    render_seconds: float
    goals: MatchGoals


@dataclass(frozen=True)
class Candidate:
    """A goal that can make a play, with the frames of the short's grid its play may start on, from the earliest to the
    latest, the one it starts on by default, and the one it ends on. Every start is before the goal, and the end after
    it."""

    event_id: int
    goal_seconds: float
    earliest: int
    default: int
    latest: int
    end: int


def short_fps(render_fps: Fraction, settings: ShortsSettings) -> Fraction:
    """The short's frame rate: the render's, up to `max_fps`."""
    return min(render_fps, Fraction(settings.max_fps))


def pick_plays(source: MatchSource, settings: ShortsSettings, fps: Fraction) -> ShortPick:
    """The plays of the short of the match `source`, at `fps`, or why it gives no short."""
    if source.goals.state != CaptureState.COMPLETE:
        return ShortPick(skip_reason=SkipReason.NO_TRUSTWORTHY_GOALS)
    candidates = match_candidates(source, settings, fps)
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
        ShortPlay(candidate.event_id, float(start / fps), candidate.goal_seconds, float(candidate.end / fps))
        for candidate, start in zip(candidates, starts)
    )
    return ShortPick(plays, ShortLayout.BLURRED_BACKGROUND)


def match_candidates(source: MatchSource, settings: ShortsSettings, fps: Fraction) -> list[Candidate]:
    """The goals of the match, whose capture is complete, that can make a play, in the order they were scored. Its
    render lasts `source.render_seconds`, and each goal is timed back from its end."""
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
        candidates.append(Candidate(goal.id, float(at), earliest, default, latest, end))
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


def make_shorts(video: Video, renders: Sequence[Render], highlights: HighlightRepository, shorts_dir: Path,
                settings: EditorJobSettings) -> list[Short]:
    """Pick the short of each of the video's matches unless it is picked already, then make it if it waits to be
    rendered, in the video's order, and return them as saved. `renders` are those of the video's matches, in the video's
    order.

    A short that can't be made, through its own fault, is recorded as failed, and the job goes on with the next one. A
    temporary error counts a try on that short and exits with TEMPORARY, so the orchestrator tries again after a wait,
    unless it was the last of shorts.max_attempts tries: then the short is failed, and the job goes on. A fault of the
    machine, such as a full disk, exits without counting a try. Either way, the shorts finished before stay as they
    are."""
    return [make_short(number, render, video, highlights, shorts_dir, settings)
            for number, render in enumerate(renders, start=1)]


def make_short(number: int, render: Render, video: Video, highlights: HighlightRepository, shorts_dir: Path,
               settings: EditorJobSettings) -> Short:
    """Pick the short of the match of `render`, the video's match `number`, unless it is picked already, then make it if
    it waits to be rendered, and return it as saved."""
    short = highlights.short_of(render.match.id)
    if short is None:
        short = pick(number, render, highlights, settings.shorts)
    elif short.state != ShortState.PENDING_RENDER:
        print(f"{tag(number)}already {short.state}")
    if short.state == ShortState.PENDING_RENDER:
        render_pending(number, short, render, video, highlights, shorts_dir, settings)
        short = highlights.short_of(render.match.id)
    return short


def pick(number: int, render: Render, highlights: HighlightRepository, settings: ShortsSettings) -> Short:
    """Pick the plays of the short of the match of `render`, or why it gets none, and save the pick."""
    goals = highlights.match_goals(render.match.id)
    chosen = pick_plays(MatchSource(render.info.seconds, goals), settings, short_fps(render.info.fps, settings))
    short = highlights.save_pick(render.match.id, chosen, settings)
    if short.skip_reason:
        why = SKIP_REASONS[short.skip_reason]
        if short.skip_reason == SkipReason.NO_TRUSTWORTHY_GOALS and goals.state != CaptureState.COMPLETE:
            why = f"{why}: {goals.problem or 'it was rendered before the renderer captured goals.'}"
        print(f"{tag(number)}none, as {why}")
    else:
        print(f"{tag(number)}{counted(len(short.plays), 'play')}")
    return short


def render_pending(number: int, short: Short, render: Render, video: Video, highlights: HighlightRepository,
                   shorts_dir: Path, settings: EditorJobSettings) -> None:
    """Make the short, of the match of `render`, that waits to be rendered, or record why it can't be."""
    try:
        picked_with = ShortsSettings.model_validate(short.settings)
    except ValidationError as error:
        problems = "; ".join(describe_errors(error))
        fail(number, highlights, short, f"The settings it was picked with no longer apply: {problems}.")
        return
    if highlights.rendered_again(short.id):
        fail(number, highlights, short, "Its match was rendered again since its plays were picked.")
        return

    fps = short_fps(render.info.fps, picked_with)
    cuts = [play_cut(play, render.video, fps) for play in short.plays]
    frames = sum(cut.frames for cut in cuts)
    rendered = shorts_dir / RENDERED_DIR_NAME / short.key
    video_path = f"{RENDERED_DIR_NAME}/{short.key}/{SHORT_FILE_NAME}"
    if media := recovered(number, rendered / SHORT_FILE_NAME, frames, fps, picked_with):
        highlights.mark_short_rendered(short.id, video_path, media)
        print(f"{tag(number)}{rendered / SHORT_FILE_NAME}, made before the job stopped, checked and kept")
        return

    work = shorts_dir / PARTIAL_DIR_NAME / short.key
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(rendered, ignore_errors=True)
    work.mkdir(parents=True)
    started = time.monotonic()
    try:
        label = draw_label(pov_name(render.match, video, settings.scraper.listed_names), work, settings, picked_with)
        render_short(cuts, label, work / SHORT_FILE_NAME, fps, picked_with)
        media = check_short(work / SHORT_FILE_NAME, frames, fps, picked_with)
        if label:
            label.unlink()
        rendered.parent.mkdir(parents=True, exist_ok=True)
        work.replace(rendered)
    except BrowserError as error:
        retry_later(number, highlights, short, f"Headless Chromium could not draw its label: {error}", picked_with)
        return
    except MediaError as error:
        fault = machine_fault(error)
        if fault == JobExit.TEMPORARY:
            retry_later(number, highlights, short, str(error), picked_with)
        elif fault is not None:
            exit_job(fault, str(error))
        else:
            fail(number, highlights, short, f"Making it failed: {error}")
        return
    except ShortCheckFailed as error:
        fail(number, highlights, short, str(error))
        return
    finally:
        shutil.rmtree(work, ignore_errors=True)
    highlights.mark_short_rendered(short.id, video_path, media)
    print(f"{tag(number)}saved {rendered / SHORT_FILE_NAME} ({media.size_bytes:,} bytes, "
          f"{media.duration_seconds:.1f} s) in {time.monotonic() - started:.0f} s")


def play_cut(play: ShortPlay, render: Path, fps: Fraction) -> PlayCut:
    """The play as frames of the short's grid, which its start and end are on."""
    start = round(play.start_seconds * fps)
    return PlayCut(render, start, round(play.end_seconds * fps) - start)


def recovered(number: int, path: Path, frames: int, fps: Fraction, settings: ShortsSettings) -> ShortMedia | None:
    """The short a stopped job left at `path`, once checked, or None if there is none or it isn't as made."""
    if not path.is_file():
        return None
    try:
        return check_short(path, frames, fps, settings)
    except (ShortCheckFailed, MediaError) as error:
        print(f"{tag(number)}{path}, left by a stopped job, is made again, as it isn't as made: {error}")
        return None


def draw_label(name: str, folder: Path, settings: EditorJobSettings, picked_with: ShortsSettings) -> Path | None:
    """Draw the short's label, with the player's `name`, in `folder`, or return None if its text is empty."""
    text = picked_with.label.replace("{name}", name)
    if not text.strip():
        return None
    query = [("text", text), ("top", str(picked_with.safe_top_percent)), ("side", str(picked_with.safe_side_percent))]
    with OverlayRenderer(settings.channel.language, settings.editor.texts) as overlays:
        return overlays.render_image(LABEL_PAGE, query, picked_with.width, picked_with.height,
                                     folder / LABEL_FILE_NAME)


def pov_name(match: Match, video: Video, listed_names: Mapping[Account, str]) -> str:
    """The name the scraper's list gives the player the video is about, else their name as the game shows it in
    `match`, else as the video has it, with runs of spaces squeezed."""
    in_game = pov_player_name(match.players)
    return " ".join(shown_name(video.player.account, video.player.name if in_game is None else in_game,
                               listed_names).split())


def tag(number: int) -> str:
    """The log's label for the short of the video's match `number`."""
    return f"Short {number}:".ljust(LOG_COLUMN)


def fail(number: int, highlights: HighlightRepository, short: Short, error: str) -> None:
    highlights.mark_render_failed(short.id, error)
    print(f"Warning:  short {number} failed: {error} The other shorts and the full video go on.")


def retry_later(number: int, highlights: HighlightRepository, short: Short, error: str,
                picked_with: ShortsSettings) -> None:
    """Count the try, which hit a temporary error, and exit so the orchestrator tries again after a wait, or, if it was
    the last try, record that the short failed."""
    tries = short.attempts + 1
    if tries >= picked_with.max_attempts:
        fail(number, highlights, short, f"Gave up after {counted(tries, 'try', 'tries')}. The last one: {error}")
        return
    highlights.record_render_retry(short.id, error)
    exit_job(JobExit.TEMPORARY, f"Try {tries} of {picked_with.max_attempts} at short {number} failed: {error}")
