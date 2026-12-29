"""Make the video of the "Top 20 goals" in progress, once every goal has its clips: from the last place to the first,
each goal's clip from its scorer's view, with the boost HUD, then a transition to its slow-motion replay, and the outro
after the last one. A card with the goal's place and scorer comes in at its start, and stays small in a corner. It saves
when each goal starts, for the description and the chapters.

It never picks a top or changes its goals: the renderer does (see render_top.py)."""

import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from autohighlights_common.jobs import (
    JobExit,
    check_writable,
    counted,
    exit_job,
    exit_on_error,
    parse_job_arguments,
    require_env,
)
from autohighlights_common.matches import Account
from autohighlights_common.media import MediaError, VideoInfo, exit_unless_match_fault, probe
from autohighlights_common.settings import EditorJobSettings, EditorSettings
from autohighlights_common.tops import ClipView, Top, TopClip, TopGoal, TopRepository, scorer_name, scorer_view

from edit_video import VIDEO_SUFFIX, check_free_space, check_same_format, exit_on_browser_error, work_folder
from hud import hud_stream, read_boost_timeline
from media import Cut, EditFailed, HudStream, Layer, Overlay, add_overlays, join
from overlays import OverlayRenderer, goal_card_query, page_query

RECORD_AGAIN = "Run --job top_record to record it again."


class ClipFailed(Exception):
    """A goal's clip can't be used, so it has to be recorded again. The message says why."""

    def __init__(self, goal: TopGoal, view: ClipView, reason: Exception):
        super().__init__(str(reason))
        self.goal = goal
        self.view = view


@dataclass(frozen=True)
class ClipSource:
    """A clip's files, what its video is like, and the part of it to show."""

    video: Path
    boost: Path | None
    info: VideoInfo
    cut: Cut

    @property
    def shown_seconds(self) -> float:
        return float(self.cut.frames / self.info.fps)

    @property
    def shown_bytes(self) -> float:
        """How much of the file the shown part takes, about."""
        return self.video.stat().st_size * self.shown_seconds / self.info.seconds


@dataclass(frozen=True)
class PlacedGoal:
    """A goal of the top, with its place, its scorer's name and its clips."""

    place: int
    goal: TopGoal
    scorer: str
    clips: Mapping[ClipView, ClipSource]


@contextmanager
def blaming(goal: TopGoal, view: ClipView) -> Iterator[None]:
    """Raise ClipFailed for the goal's clip if the block finds its files at fault."""
    try:
        yield
    except EditFailed as error:
        raise ClipFailed(goal, view, error) from error
    except MediaError as error:
        exit_unless_match_fault(error)
        raise ClipFailed(goal, view, error) from error


def shown_part(clip: TopClip, info: VideoInfo) -> Cut:
    """The frames of the clip's video to show. Raises EditFailed if the video doesn't have them."""
    start = max(round((info.seconds + clip.start_to_end) * info.fps), 0)
    stop = round((info.seconds + clip.stop_to_end) * info.fps)
    if stop <= start:
        raise EditFailed(f"{clip.video} lasts {info.seconds:.2f} s, too short to show from {-clip.start_to_end:.2f} to "
                         f"{-clip.stop_to_end:.2f} s before its end.")
    return Cut(start, stop - start)


def find_clips(top: Top, clips: Mapping[tuple[int, ClipView], TopClip], renders_dir: Path,
               listed_names: Mapping[Account, str]) -> list[PlacedGoal]:
    """The top's goals in the order they play, from the last place to the first, with their clips' files, checked before
    any of the long work starts."""
    placed = []
    for place, goal in reversed(list(enumerate(top.goals, start=1))):
        sources = {}
        for view in ClipView:
            clip = clips[goal.event.id, view]
            video, boost = renders_dir / clip.video, renders_dir / clip.boost if clip.boost else None
            for path in filter(None, (video, boost)):
                if not path.is_file():
                    exit_job(JobExit.SETUP, f"A clip of goal #{place} was not found: {path}. Check folders.renders in "
                                            f"settings.toml. If the file is gone: {RECORD_AGAIN}")
            with blaming(goal, view):
                info = probe(video)
                sources[view] = ClipSource(video, boost, info, shown_part(clip, info))
        placed.append(PlacedGoal(place, goal, scorer_name(goal, listed_names), sources))
    check_same_format({source.video.name: source.info for each in placed for source in each.clips.values()},
                      f"Delete the clips recorded with the wrong OBS settings from folders.renders. {RECORD_AGAIN}")
    return placed


def goal_starts(goals: Sequence[PlacedGoal]) -> dict[int, float]:
    """When each goal starts in the video, in seconds, by its event ID."""
    starts, frames = {}, 0
    for each in goals:
        fps = each.clips[ClipView.PLAYER].info.fps
        starts[each.goal.event.id] = float(frames / fps)
        frames += sum(source.cut.frames for source in each.clips.values())
    return starts


def scorer_hud(each: PlacedGoal, overlays: OverlayRenderer, listed_names: Mapping[Account, str],
               settings: EditorSettings) -> HudStream:
    """The boost HUD of the part shown of the scorer's clip. The boost timeline has the names the game shows."""
    source, players = each.clips[ClipView.PLAYER], each.goal.players
    # Its times are counted back from the end of the file: this counts them from the start of the part shown.
    seconds_from_start = source.info.seconds - float(source.cut.start / source.info.fps)
    timeline = read_boost_timeline(source.boost, players, seconds_from_start, settings.min_demolished_seconds)
    sprites = overlays.render_hud(page_query(scorer_view(each.goal, listed_names)), source.info)
    return hud_stream(sprites, timeline, players, replace(source.info, seconds=source.shown_seconds))


def goal_layers(card: Overlay, transition: Overlay, source: ClipSource) -> dict[ClipView, tuple[Layer, ...]]:
    """What goes over each clip of a goal whose scorer's clip is `source`: the card, small once its animation is over,
    and the transition, which starts at the end of the scorer's clip and ends on the replay, where its tag stays."""
    card_frames, transition_frames, cut = (round(seconds * source.info.fps) for seconds in
                                           (card.seconds, transition.seconds, transition.cut_seconds))

    def small_card(start: int) -> Layer:
        return Layer(card.folder, start, card_frames - 1, 1, stays=True)

    return {
        ClipView.PLAYER: (small_card(card_frames), Layer(transition.folder, source.cut.frames - cut, 0, cut)),
        ClipView.REPLAY: (small_card(0), Layer(transition.folder, 0, cut, transition_frames - cut, stays=True)),
    }


def edit(goals: Sequence[PlacedGoal], dest: Path, work_dir: Path, settings: EditorJobSettings) -> VideoInfo:
    """Write the video of `goals`, in their order, to `dest`, and return what it is like."""
    # The parts and the video joined from them take less than the shown parts of the clips do. The HUD is never stored.
    check_free_space(work_dir, round(sum(source.shown_bytes for each in goals for source in each.clips.values())))
    listed_names, parts = settings.scraper.listed_names, []

    def add_part(each: PlacedGoal, view: ClipView, layers: Sequence[Layer], hud: HudStream | None = None,
                 card: Overlay | None = None, outro: Overlay | None = None) -> None:
        source, part = each.clips[view], work_dir / f"part_{each.place}_{view}.mov"
        add_overlays(source.video, source.info, hud, card, outro, part, settings.editor, source.cut,
                     layers)
        parts.append(part)

    with OverlayRenderer(settings.channel.language, settings.editor.texts) as overlays:
        # The same for every goal, as the clips all have the same size and frame rate.
        transition = overlays.render("replay_transition", [], goals[0].clips[ClipView.PLAYER].info,
                                     work_dir / "transition")
        for each in goals:
            print(f"Goal #{each.place}: {each.scorer}")
            info = each.clips[ClipView.PLAYER].info
            with work_folder(work_dir, "overlays") as frames_dir:
                with blaming(each.goal, ClipView.PLAYER):
                    card = overlays.render("goal_card",
                                           goal_card_query(each.place, each.scorer, each.goal.event.scorer_team), info,
                                           frames_dir / "card")
                    layers = goal_layers(card, transition, each.clips[ClipView.PLAYER])
                    add_part(each, ClipView.PLAYER, layers[ClipView.PLAYER],
                             scorer_hud(each, overlays, listed_names, settings.editor), card)
                with blaming(each.goal, ClipView.REPLAY):
                    outro = overlays.render("outro", [], info, frames_dir / "outro") if each is goals[-1] else None
                    add_part(each, ClipView.REPLAY, layers[ClipView.REPLAY], outro=outro)
    joined = work_dir / dest.name
    join(parts, joined, settings.editor)
    edited = probe(joined)
    joined.replace(dest)
    return edited


def not_ready(top: Top | None, clips: Mapping[tuple[int, ClipView], TopClip], edits_dir: Path) -> str | None:
    """Why there is no top to edit now, or None if there is one."""
    if top is None:
        return "No top is in progress."
    if not top.complete:
        return f"Top {top.number} waits for {counted(top.missing, 'more goal')}."
    missing = sum((goal.event.id, view) not in clips for goal in top.goals for view in ClipView)
    if missing:
        return f"Top {top.number} waits for {counted(missing, 'clip')}: --job top_record records them."
    if top.edited and (edits_dir / top.video).is_file():
        return f"Top {top.number} is already edited: {edits_dir / top.video}. To edit it again, delete the file."
    return None


def as_clock(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02}"


def main() -> None:
    check = parse_job_arguments(__doc__).check
    settings = EditorJobSettings.from_env()
    renders_dir = Path(require_env("RENDERS_DIR"))
    edits_dir = Path(require_env("EDITS_DIR"))

    with exit_on_error(), exit_on_browser_error():
        if check:
            TopRepository.check_connection()
            check_writable(edits_dir, "folders.edits")
            print("Ready:    the DB accepts the settings.")
            return
        with TopRepository.from_env() as tops:
            top = tops.unfinished_top()
            clips = tops.clips(top.id) if top else {}
            if reason := not_ready(top, clips, edits_dir):
                print(reason)
                return

            print(f"Top {top.number}:    {counted(len(top.goals), 'goal')}")
            started = time.monotonic()
            dest = edits_dir / f"top-{top.id}{VIDEO_SUFFIX}"
            try:
                goals = find_clips(top, clips, renders_dir, settings.scraper.listed_names)
                with work_folder(edits_dir, dest.stem) as work_dir:
                    edited = edit(goals, dest, work_dir, settings)
            except ClipFailed as error:
                # A failed try of the goal, so one whose clips never work is dropped in the end.
                tops.add_render_attempt(error.goal.event.id)
                tops.forget_clip(error.goal.event.id, error.view)
                sys.exit(f"The {error.view} clip of goal #{top.goals.index(error.goal) + 1} can't be used: {error} "
                         f"{RECORD_AGAIN}")
            except MediaError as error:
                exit_unless_match_fault(error)
                sys.exit(f"Joining the clips of top {top.number} failed: {error}")
            starts = goal_starts(goals)
            tops.mark_edited(top.id, dest.name, starts)

    for each in goals:
        print(f"Starts:   {as_clock(starts[each.goal.event.id])} #{each.place} {each.scorer}")
    print(f"Saved:    {dest} ({dest.stat().st_size:,} bytes)")
    print(f"Length:   {edited.seconds:.0f} s")
    print(f"Took:     {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
