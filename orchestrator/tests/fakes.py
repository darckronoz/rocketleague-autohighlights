"""In-memory stand-ins for the DB's tables and the jobs, so the stages run without Docker, the game or the DB."""

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

from autohighlights_common.highlights import (
    PackagedShort,
    ShortCounts,
    ShortProgress,
    ShortQueue,
    ShortStage,
    ShortState,
)
from autohighlights_common.matches import Eligibility, MatchProgress, MatchStatus, Player
from autohighlights_common.tops import ProcessingTop, TopCounts, TopProgress, TopStep
from autohighlights_common.videos import VideoProgress, VideoQueue, VideoStatus, WaitingVideo

from popups import Answer, Buttons
from readiness import CHECK
from run_pipeline import STAGES
from shorts import SHORTS_METADATA, SHORTS_UPLOAD
from settings import EXAMPLE_FILE, RunSettings, check_settings, read_settings_file
from stages import Run
from steps import Step, StepResult
from tops import JOBS

# settings.toml as copied from settings.example.toml, with every default, and checked.
EXAMPLE_SETTINGS = read_settings_file(EXAMPLE_FILE)
SETTINGS = check_settings(EXAMPLE_SETTINGS)

READY, DOWNLOADED, RENDERED = MatchStatus.READY, MatchStatus.DOWNLOADED, MatchStatus.RENDERED
# How many matches each video that the fake scraper makes has.
MATCHES_PER_VIDEO = 2

# A fake job run: it changes the DB as the real job would, and returns how it ended.
Job = Callable[["FakeMatches"], StepResult]


@dataclass(frozen=True)
class FakeVideo:
    """A video to put in FakeMatches: the status of each of its matches, and its own fields."""

    matches: tuple[MatchStatus, ...]
    fields: dict


def video(*matches: MatchStatus, status: VideoStatus = VideoStatus.ASSEMBLING, **fields) -> FakeVideo:
    return FakeVideo(matches, {"status": status, **fields})


def edited(**fields) -> FakeVideo:
    return video(RENDERED, RENDERED, status=VideoStatus.EDITED, **fields)


def uploaded_to_youtube() -> FakeVideo:
    """With its thumbnail, waiting for YouTube to process it."""
    return edited(titled=True, thumbnail_set=True)


class FakeMatches:
    """The videos and their matches, with the queries the orchestrator uses. IDs count from 1, in the order given, and
    each video's player is called after its ID, as in "P1". Calling it opens it, as `MatchRepository.from_env` and
    `with` do. With `locked`, another run holds the run lock."""

    def __init__(self, *videos: FakeVideo, locked: bool = False):
        self.videos: dict[int, VideoProgress] = {}
        self.matches: dict[int, MatchProgress] = {}
        # The video each match is in. A failed one is in none.
        self.video_of: dict[int, int] = {}
        self.locked = locked
        # Which replays the last count of the unused ones took.
        self.eligibility: Eligibility | None = None
        self._last_video_id = 0
        for new in videos:
            self.add(new)

    def __call__(self) -> "FakeMatches":
        return self

    def __enter__(self) -> "FakeMatches":
        return self

    def __exit__(self, *exc_info) -> None:
        pass

    def add(self, new: FakeVideo) -> None:
        self._last_video_id += 1
        video_id = self._last_video_id
        self.videos[video_id] = VideoProgress(video_id, Player(f"P{video_id}", "steam", str(video_id)), **new.fields)
        for status in new.matches:
            self.add_match(video_id, status)

    def add_match(self, video_id: int, status: MatchStatus = READY) -> None:
        match_id = len(self.matches) + 1
        self.matches[match_id] = MatchProgress(UUID(int=match_id), status)
        self.video_of[match_id] = video_id

    def try_lock(self, name: str) -> bool:
        return not self.locked

    def lock_held(self, name: str) -> bool:
        return self.locked

    def count_matches(self, status: MatchStatus, videos: Collection[int] | None = None) -> int:
        return len(self._matches_in(status, videos))

    def next_match(self, status: MatchStatus) -> SimpleNamespace | None:
        waiting = self._matches_in(status)
        if not waiting:
            return None
        match_id = min(waiting, key=lambda each: (self.video_of[each], each))
        return SimpleNamespace(id=match_id, video_id=self.video_of[match_id],
                               ballchasing_id=self.matches[match_id].ballchasing_id)

    def match_progress(self, match_id: int) -> MatchProgress:
        return self.matches[match_id]

    def count_videos(self, queue: VideoQueue, videos: Collection[int] | None = None) -> int:
        return len(self._videos_in(queue, videos))

    def next_video(self, queue: VideoQueue) -> int | None:
        return min(self._videos_in(queue), default=None)

    def video_progress(self, video_id: int) -> VideoProgress:
        if video_id not in self.videos:
            raise LookupError(f"Video {video_id} does not exist.")
        return self.videos[video_id]

    def videos_in_progress(self) -> list[int]:
        order = [*self._videos_in(VideoQueue.UPLOAD), *self._videos_in(VideoQueue.METADATA),
                 *self._videos_in(VideoQueue.EDIT)]
        assembling = [video_id for video_id, row in self.videos.items()
                      if row.status == VideoStatus.ASSEMBLING and video_id not in order]
        return order + sorted(assembling, key=lambda video_id: READY in self.statuses_of(video_id))

    def count_incomplete_videos(self) -> int:
        return self.count_videos_by_status()[VideoStatus.INCOMPLETE]

    def count_videos_by_status(self) -> dict[VideoStatus, int]:
        return {status: sum(row.status == status for row in self.videos.values()) for status in VideoStatus}

    def count_failed_matches(self) -> int:
        return sum(row.failed for row in self.matches.values())

    def count_unused_replays(self, eligibility: Eligibility) -> int:
        self.eligibility = eligibility
        return 7

    def next_upload(self) -> int | None:
        return self.next_video(VideoQueue.UPLOAD)

    def processing_uploads(self) -> list[VideoProgress]:
        return [row for row in self.videos.values() if row.status == VideoStatus.EDITED and row.thumbnail_set]

    def wait_for_user(self, video_id: int, reason: str) -> None:
        self.change_video(video_id, status=VideoStatus.WAITING_FOR_USER, error=reason)

    def waiting_for_user(self) -> list[WaitingVideo]:
        return [WaitingVideo(row.id, row.player, row.error) for row in self.videos.values()
                if row.status == VideoStatus.WAITING_FOR_USER]

    def resume_waiting(self) -> int:
        waiting = self.waiting_for_user()
        for each in waiting:
            self.change_video(each.id, status=VideoStatus.ASSEMBLING, error=None)
        return len(waiting)

    def change_video(self, video_id: int, **fields) -> None:
        self.videos[video_id] = replace(self.videos[video_id], **fields)

    def change_match(self, match_id: int, **fields) -> None:
        self.matches[match_id] = replace(self.matches[match_id], **fields)

    def fail_match(self, match_id: int, error: str) -> None:
        self.change_match(match_id, status=MatchStatus.FAILED, error=error)
        self.change_video(self.video_of.pop(match_id), status=VideoStatus.INCOMPLETE,
                          error=f"It lost match {self.matches[match_id].ballchasing_id}: {error}")

    def release(self, video_id: int) -> None:
        """Delete the video. Its matches wait for another."""
        del self.videos[video_id]
        for match_id in [each for each, of in self.video_of.items() if of == video_id]:
            del self.video_of[match_id]
            self.change_match(match_id, status=MatchStatus.PENDING)

    def statuses_of(self, video_id: int) -> list[MatchStatus]:
        return [self.matches[match_id].status for match_id, of in self.video_of.items() if of == video_id]

    def match_statuses(self) -> list[MatchStatus]:
        return [row.status for row in self.matches.values()]

    def video_statuses(self) -> list[VideoStatus]:
        return [row.status for row in self.videos.values()]

    def on_youtube(self) -> list[int]:
        """The IDs of the videos YouTube has, with their thumbnail."""
        return [row.id for row in self.videos.values() if row.thumbnail_set and not row.failed]

    def _matches_in(self, status: MatchStatus, videos: Collection[int] | None = None) -> list[int]:
        return [match_id for match_id, video_id in self.video_of.items()
                if self.matches[match_id].status == status
                and self.videos[video_id].status == VideoStatus.ASSEMBLING and (videos is None or video_id in videos)]

    def _videos_in(self, queue: VideoQueue, videos: Collection[int] | None = None) -> list[int]:
        def waits(row: VideoProgress) -> bool:
            if queue == VideoQueue.EDIT:
                return row.status == VideoStatus.ASSEMBLING and set(self.statuses_of(row.id)) == {RENDERED}
            if row.status != VideoStatus.EDITED:
                return False
            return not row.titled if queue == VideoQueue.METADATA else row.titled and not row.thumbnail_set

        return [row.id for row in self.videos.values() if waits(row) and (videos is None or row.id in videos)]


class FakeShorts:
    """The shorts, in the states given, with the queries the orchestrator uses. IDs count from 1, and each short's key
    is called after its ID, as in "s1". Calling it opens it, as FakeMatches."""

    def __init__(self, *states: ShortState, counts: ShortCounts = ShortCounts(), packaged: tuple[PackagedShort, ...] = ()):
        self.shorts: dict[int, ShortProgress] = {}
        self.counts = counts
        self.packaged = packaged
        # The videos of the shorts, once FakeJobs sets them, and the one each short's match is in, if any.
        self.matches: FakeMatches | None = None
        self.video_of: dict[int, int] = {}
        for state in states:
            self.add(state)

    def __call__(self) -> "FakeShorts":
        return self

    def __enter__(self) -> "FakeShorts":
        return self

    def __exit__(self, *exc_info) -> None:
        pass

    def add(self, state: ShortState, video_id: int | None = None, **fields) -> None:
        short_id = len(self.shorts) + 1
        if video_id is not None:
            self.video_of[short_id] = video_id
        self.shorts[short_id] = ShortProgress(short_id, f"s{short_id}", state, **fields)

    def change(self, short_id: int, **fields) -> None:
        self.shorts[short_id] = replace(self.shorts[short_id], **fields)

    def next_short(self, queue: ShortQueue, skip: Collection[int] = ()) -> ShortProgress | None:
        return next(iter(self._waiting(queue, skip)), None)

    def count_shorts(self, queue: ShortQueue, skip: Collection[int] = ()) -> int:
        return len(self._waiting(queue, skip))

    def short_progress(self, short_id: int) -> ShortProgress:
        return self.shorts[short_id]

    def last_short_id(self) -> int:
        return max(self.shorts, default=0)

    def shorts_after(self, short_id: int, also: Collection[int] = ()) -> list[ShortProgress]:
        return [short for short in self.shorts.values() if short.id > short_id or short.id in also]

    def processing_uploads(self) -> list[ShortProgress]:
        return [short for short in self.shorts.values() if short.state == ShortState.PROCESSING]

    def short_counts(self) -> ShortCounts:
        return self.counts

    def packaged_shorts(self, limit: int) -> list[PackagedShort]:
        return list(self.packaged[:limit])

    def states(self) -> list[ShortState]:
        return [short.state for short in self.shorts.values()]

    def _waiting(self, queue: ShortQueue, skip: Collection[int]) -> list[ShortProgress]:
        def waits(short: ShortProgress) -> bool:
            if queue == ShortQueue.PACKAGE:
                return short.state == ShortState.RENDERED
            video = self.matches.videos.get(self.video_of.get(short.id)) if self.matches else None
            return short.state == ShortState.READY and (
                video is None or video.thumbnail_set
                or video.status in (VideoStatus.UPLOADED, VideoStatus.CLEANED, VideoStatus.FAILED))

        return [short for short in self.shorts.values() if waits(short) and short.id not in skip]


TOP_STEPS = {JOBS[step].step: step for step in TopStep}


class FakeTops:
    """The tops, with the queries the orchestrator uses. `needs` is what the first one needs next, if one is due, and
    `goals` how many wait for the next one, which is due once there are enough. Calling it opens it, as FakeMatches."""

    def __init__(self, needs: TopStep | None = None, goals: int = 0, processing: tuple[int, ...] = ()):
        self.top = TopProgress(1, needs, None if needs is TopStep.RECORD else 1) if needs else None
        self.goals = goals
        self.processing = {top_id: ProcessingTop(top_id, top_id, f"youtube{top_id}") for top_id in processing}
        self.errors: dict[int, tuple[int, str]] = {}
        self.warning: str | None = None
        self.uploaded = 0

    def __call__(self) -> "FakeTops":
        return self

    def __enter__(self) -> "FakeTops":
        return self

    def __exit__(self, *exc_info) -> None:
        pass

    def progress(self, goals_to_pick_from: int) -> TopProgress | None:
        if self.top is None and self.goals >= goals_to_pick_from:
            return TopProgress(self._last_id() + 1, TopStep.RECORD)
        return self.top

    def unfinished_top(self) -> TopProgress | None:
        return self.top

    def count_usable_goals(self) -> int:
        return self.goals

    def processing_uploads(self) -> list[ProcessingTop]:
        return list(self.processing.values())

    def upload_errors(self, top_ids: Collection[int]) -> dict[int, tuple[int, str]]:
        return {top_id: error for top_id, error in self.errors.items() if top_id in top_ids}

    def warning_of(self, top_id: int) -> str | None:
        return self.warning

    def top_counts(self) -> TopCounts:
        return TopCounts(self.goals, len(self.processing), self.uploaded, len(self.errors))

    def advance(self, step: TopStep, goals_to_pick_from: int) -> None:
        """Do what the job of `step` does when it works."""
        top = self.progress(goals_to_pick_from)
        if top is None or top.step is not step:
            return
        top_id = top.id or top.number
        if step is TopStep.RECORD and top.id is None:
            self.goals = 0
        if step is TopStep.UPLOAD:
            self.top = None
            self.processing[top_id] = ProcessingTop(top_id, top.number, f"youtube{top_id}")
        else:
            steps = list(TopStep)
            self.top = replace(top, id=top_id, step=steps[steps.index(step) + 1])

    def process(self) -> None:
        """Do what the uploader's check does once YouTube is done with every top."""
        self.uploaded += len(self.processing)
        self.processing.clear()

    def fail_processing(self, top_id: int, error: str) -> None:
        self.errors[top_id] = self.processing.pop(top_id).number, error

    def _last_id(self) -> int:
        return max([*self.processing, *self.errors, self.uploaded], default=0)


STAGE_OF = {stage.step.name: stage for stage in STAGES}
SCRAPE_COUNT = "SCRAPE_COUNT="
SKIP_SHORTS = "SKIP_SHORTS="
NO_MORE_REPLAYS = "no other player has enough unused replays."
# What each stage's job writes about the match or video it takes when it succeeds.
SUCCESS = {
    "downloader": {"status": DOWNLOADED},
    "renderer": {"status": RENDERED},
    "editor": {"status": VideoStatus.EDITED},
    "metadata": {"titled": True},
    "uploader": {"thumbnail_set": True},
}


def takes_next(job: str, exit_code: int = 0, last_line: str = "", **fields) -> Job:
    """A run of the stage's job that writes `fields` on the match or video it takes, if one waits, and exits with
    `exit_code` after printing `last_line`."""

    def run(matches: FakeMatches) -> StepResult:
        queue = STAGE_OF[job].queue
        item = queue.next(matches)
        if item is not None and fields:
            (matches.change_match if queue.noun == "match" else matches.change_video)(item.id, **fields)
        return StepResult(exit_code, last_line)

    return run


def fails_match(job: str, error: str) -> Job:
    """A run of the downloader, the renderer or the editor that fails a match: the one it takes, or the first one of
    the video it takes. Its video is then incomplete."""

    def run(matches: FakeMatches) -> StepResult:
        item = STAGE_OF[job].queue.next(matches)
        match_id = item.id if STAGE_OF[job].queue.noun == "match" else next(
            each for each, video_id in matches.video_of.items() if video_id == item.id)
        matches.fail_match(match_id, error)
        return StepResult(1, f"Marked as failed. {error}")

    return run


def succeeds(job: str) -> Job:
    return takes_next(job, **SUCCESS.get(job, {}))


def exits(exit_code: int, last_line: str = "") -> Job:
    """A run that changes nothing."""
    return lambda matches: StepResult(exit_code, last_line)


class FakeJobs:
    """A fake `run_step`. Each run of a job takes the next of its `queued` runs. Otherwise a stage's job succeeds, the
    scraper finds as many of the `new_videos` left on ballchasing as it is asked for, after giving each incomplete
    video one of the `spare_matches`, or letting it go once they run out, and any other job changes nothing. A job's
    check, its run with --check, takes the next of its `checks`, and is ready once they run out.

    The editor first makes `shorts_per_video` shorts in `shorts`, whatever becomes of its video. The metadata job for
    the shorts only packages the oldest rendered one, but for those it is told to skip, and the uploader for the shorts
    only uploads the oldest ready one the same way. `packaging` and `uploading` hold how each short that isn't packaged
    or uploaded ends, by ID: failed with that error, or left as it was, with that result.

    Each job of the tops does its part of the one in `tops`, unless it has a queued run, which gets `tops`."""

    def __init__(self, matches: FakeMatches, new_videos: int = 0, spare_matches: int = 0,
                 checks: dict[str, list[Job]] | None = None, shorts: FakeShorts | None = None,
                 shorts_per_video: int = 0, packaging: dict[int, str | StepResult] | None = None,
                 uploading: dict[int, str | StepResult] | None = None, tops: FakeTops | None = None,
                 **queued: list[Job]):
        self.matches = matches
        self.new_videos = new_videos
        self.spare_matches = spare_matches
        self.checks = checks or {}
        self.shorts = shorts or FakeShorts()
        self.shorts_per_video = shorts_per_video
        self.shorts.matches = matches
        self.tops = tops or FakeTops()
        self.packaging = packaging or {}
        self.uploading = uploading or {}
        self.queued = queued
        # The name of each step run, followed by --check for a check.
        self.calls: list[str] = []
        # How many videos each run of the scraper was asked for.
        self.scraped: list[int] = []

    def __call__(self, step: Step, log: logging.Logger) -> StepResult:
        log.info("%s.", step.description)
        if step.command[-1] == CHECK:
            self.calls.append(f"{step.name} {CHECK}")
            checks = self.checks.get(step.name)
            return (checks.pop(0) if checks else exits(0, "Ready:    the settings work."))(self.matches)
        self.calls.append(step.name)
        if step.name == "scraper":
            self.scraped.append(int(next(arg.removeprefix(SCRAPE_COUNT) for arg in step.command
                                         if arg.startswith(SCRAPE_COUNT))))
        if step.name == SHORTS_METADATA:
            return self._take_short(step, ShortQueue.PACKAGE, self.packaging, ShortState.READY, ShortStage.METADATA)
        if step.name == SHORTS_UPLOAD:
            return self._take_short(step, ShortQueue.UPLOAD, self.uploading, ShortState.PROCESSING, ShortStage.UPLOAD)
        if step.name in TOP_STEPS:
            if self.queued.get(step.name):
                return self.queued[step.name].pop(0)(self.tops)
            self.tops.advance(TOP_STEPS[step.name], SETTINGS.top.goals_to_pick_from)
            return StepResult(0)
        if step.name == "editor":
            for _ in range(self.shorts_per_video):
                self.shorts.add(ShortState.RENDERED, self.matches.next_video(VideoQueue.EDIT))
        queued = self.queued.get(step.name)
        if queued:
            job = queued.pop(0)
        elif step.name in STAGE_OF:
            job = succeeds(step.name)
        elif step.name == "scraper":
            job = self._finds(self.scraped[-1])
        else:
            job = exits(0)
        return job(self.matches)

    def _take_short(self, step: Step, queue: ShortQueue, endings: dict[int, str | StepResult], done: ShortState,
                    stage: ShortStage) -> StepResult:
        skip = next((arg.removeprefix(SKIP_SHORTS) for arg in step.command if arg.startswith(SKIP_SHORTS)), "")
        short = self.shorts.next_short(queue, [int(each) for each in skip.split(",") if each])
        if short is None:
            return StepResult(0, "No shorts wait.")
        ends = endings.get(short.id)
        if isinstance(ends, StepResult):
            return ends
        if ends:
            self.shorts.change(short.id, state=ShortState.FAILED, failed_stage=stage, error=ends)
        else:
            self.shorts.change(short.id, state=done)
        return StepResult(0)

    def _finds(self, count: int) -> Job:
        """A run of the scraper that gets up to `count` videos ready to download."""

        def run(matches: FakeMatches) -> StepResult:
            found = 0
            for video_id in [row.id for row in matches.videos.values() if row.status == VideoStatus.INCOMPLETE]:
                if found == count:
                    break
                if self.spare_matches:
                    self.spare_matches -= 1
                    matches.add_match(video_id)
                    matches.change_video(video_id, status=VideoStatus.ASSEMBLING, error=None)
                    found += 1
                else:
                    matches.release(video_id)
            while found < count and self.new_videos:
                self.new_videos -= 1
                matches.add(video(*[READY] * MATCHES_PER_VIDEO))
                found += 1
            return StepResult(0, found_line(found, count))

        return run


def found_line(found: int, count: int) -> str:
    """The scraper's last line."""
    if found == count:
        return f"Found:    the replays of {found} videos."
    return f"Found the replays of {found} of {count} videos: {NO_MORE_REPLAYS}"


class FakeUser:
    """A fake `ask`. Each question gets the next of `answers`, or no answer once they run out."""

    def __init__(self, *answers: Answer | None):
        self.answers = list(answers)
        self.questions: list[tuple[str, Buttons]] = []
        # How long each question waited for an answer.
        self.timeouts: list[timedelta] = []

    def __call__(self, text: str, buttons: Buttons, timeout: timedelta) -> Answer | None:
        self.questions.append((text, buttons))
        self.timeouts.append(timeout)
        return self.answers.pop(0) if self.answers else None


def fake_run(log: logging.Logger, jobs: FakeJobs, waits: list[float] | None = None, user: FakeUser | None = None,
             told: list[str] | None = None, settings: RunSettings = SETTINGS.run,
             shorts_enabled: bool = False) -> Run:
    """A run of the fake jobs on their fake DB, with the run's `settings`. It adds each wait to `waits` instead
    of sleeping, asks `user`, who answers nothing by default, adds what it tells the user to `told`, and passes the
    jobs their settings in an environment of its own. Shorts are off by default, as in the example."""
    run = Run(
        log,
        open_matches=jobs.matches,
        open_shorts=jobs.shorts,
        open_tops=jobs.tops,
        execute=jobs,
        sleep=(waits if waits is not None else []).append,
        ask=user or FakeUser(),
        tell=(told if told is not None else []).append,
        environ={},
    )
    run.settings = settings
    run.shorts_enabled = shorts_enabled
    run.top = SETTINGS.top
    return run
