"""The "Top 20 goals" videos of a run. Once a top is due, the run takes it through its four jobs, from the recording of its
clips to its upload, before its next batch. The DB says what the top needs next, so a stopped run goes on where it was.
A top that can't be made now is left for the next run, and never stops this one."""

from dataclasses import dataclass, replace

from autohighlights_common.jobs import JobExit, counted
from autohighlights_common.tops import TopProgress, TopStep, top_label

from stages import Note, Run, ask_to_fix, wait_to_retry, with_db
from steps import RunStopped, Step, StepResult, job_step, renderer_step, start_step

TOP = "top"
TOP_RECORD = "top_record"
TOP_EDIT = "top_edit"
TOP_METADATA = "top_metadata"
TOP_UPLOAD = "top_upload"
# The Docker job and its script that do each part but the recording, which runs outside Docker.
SCRIPTS = {TOP_EDIT: ("editor", "edit_top.py"), TOP_METADATA: ("metadata", "top_metadata.py"),
           TOP_UPLOAD: ("uploader", "upload_top.py")}


@dataclass(frozen=True)
class TopJob:
    """The job that does what a top needs next. The log says what a run does, as in "Editing"."""

    step: str
    doing: str


JOBS = {
    TopStep.RECORD: TopJob(TOP_RECORD, "Recording the clips of"),
    TopStep.EDIT: TopJob(TOP_EDIT, "Editing"),
    TopStep.METADATA: TopJob(TOP_METADATA, "Making the thumbnail and title for"),
    TopStep.UPLOAD: TopJob(TOP_UPLOAD, "Uploading"),
}


def top_step(name: str, description: str, *args: str) -> Step:
    """One run of the script that does the part `name` of a top, with `args` added to its command line."""
    if name == TOP_RECORD:
        return renderer_step(description, *args, name=name, script="render_top.py")
    job, script = SCRIPTS[name]
    return replace(job_step(job, description, "python", script, *args), name=name)


def make_top(run: Run) -> bool:
    """Take the top in progress, or the next one if it is due, through what it lacks until YouTube has it. Returns
    whether YouTube got it.

    A job that fails with a temporary error runs again after a wait. One that needs the user asks them. Once YouTube
    takes no more uploads, uploads are paused and the top waits for the next run. After any other failure, or once the
    retries are used up or the editor could not use too many clips, the top is set aside for the rest of the run.
    Raises RunStopped if the user chooses to stop the run, or if the DB can't be read."""
    result = run.tops
    result.looked = True
    retry = unusable = 0
    before = _progress(run)
    while before and not result.set_aside:
        if before.step is TopStep.UPLOAD and run.uploads_paused:
            run.log.info("%s waits for the next run to upload it: uploads are paused.", _name(before))
            return False
        job = JOBS[before.step]
        step = top_step(job.step, f"{job.doing} {top_label(before.number)}")
        outcome = start_step(step, run.log, run.execute)
        after = _progress(run)
        if before.step is TopStep.UPLOAD and (after is None or after.id != before.id):
            return _uploaded(before, run)
        changed = after != before
        if outcome.exit_code == JobExit.YOUTUBE_LIMIT:
            run.pause_uploads(outcome)
            return False
        if outcome.exit_code == JobExit.NEEDS_USER:
            retry = 0
            why = ask_to_fix(job.step, top_label(before.number), outcome, "go on with this top.",
                             "leave this top for the next run, and go on with this run.", run)
            if why:
                _set_aside(before, job, f"{_reason(outcome)} It was left, as {why}.", run)
        elif outcome.exit_code == JobExit.TEMPORARY:
            retry = 1 if changed else retry + 1
            if retry > len(run.settings.retry_waits):
                _fail(before, job, f"It failed with a temporary error {counted(retry, 'time')} in a row"
                                   f"{outcome.reason()}", run)
            else:
                wait_to_retry(retry, step, outcome, run)
        elif outcome.exit_code == JobExit.SETUP or not changed:
            _fail(before, job, _reason(outcome), run)
        else:
            retry = 0
            if before.step is TopStep.EDIT and outcome.exit_code != 0:
                unusable += 1
                if unusable >= run.top.max_failed_goals:
                    _fail(before, job, f"{counted(unusable, 'clip')} could not be used in this run"
                                       f"{outcome.reason()}", run)
        if after is None and not result.set_aside:
            _tell(run, f"{_name(before)} waits for more goals: too few are left to replace those dropped. A later run "
                       "goes on with it.")
        before = after
    return False


def follow_tops(run: Run) -> None:
    """Remember the tops YouTube is processing, whichever run uploaded them, so `recount_tops` tells if one fails."""
    result = run.tops
    result.looked = True
    processing = with_db(run.open_tops, lambda tops: tops.processing_uploads())
    result.followed.update(top.id for top in processing)


def recount_tops(run: Run) -> None:
    """Tell the user about each top YouTube could not process. It no longer counts toward the run's videos."""
    result = run.tops
    if not result.followed:
        return
    for top_id, (number, error) in with_db(run.open_tops, lambda tops: tops.upload_errors(result.followed)).items():
        result.followed.discard(top_id)
        result.made.pop(top_id, None)
        _lost(number, error, run)


def summarize_tops(run: Run) -> None:
    """Log the tops the run put on YouTube, and how many goals wait for the next one. `log_summary` has those that
    failed. A DB that can't be read is logged, and changes nothing else."""
    result = run.tops
    if not result.looked:
        return
    for number in result.made.values():
        run.log.info("Top %d is on YouTube.", number)
    try:
        log_goals_waiting(run)
    except RunStopped as error:
        run.log.warning("Could not count the goals that wait for a top: %s", error)


def log_goals_waiting(run: Run) -> None:
    waiting = with_db(run.open_tops, lambda tops: tops.count_usable_goals())
    run.log.info("Goals waiting for the next top: %d of %d.", waiting, run.top.goals_to_pick_from)


def _progress(run: Run) -> TopProgress | None:
    return with_db(run.open_tops, lambda tops: tops.progress(run.top.goals_to_pick_from))


def _uploaded(top: TopProgress, run: Run) -> bool:
    """Count the top, whose upload ended. Returns False if YouTube lost it before it got its thumbnail."""
    lost, warning = with_db(run.open_tops, lambda tops: (tops.upload_errors([top.id]), tops.warning_of(top.id)))
    if lost:
        _lost(*lost[top.id], run)
        return False
    run.tops.made[top.id] = top.number
    run.tops.followed.add(top.id)
    run.log.info("Uploaded: %s.", top_label(top.number))
    if warning:
        _tell(run, f"Warning for {top_label(top.number)}: {warning}")
    return True


def _lost(number: int, error: str, run: Run) -> None:
    run.tops.failed.append(Note(top_label(number), "uploader", error))
    _tell(run, f"{top_label(number).capitalize()} failed: {error.rstrip('.')}. Its goals and its number stay used.")


def _fail(top: TopProgress, job: TopJob, reason: str, run: Run) -> None:
    run.tops.failed.append(Note(top_label(top.number), job.step, reason))
    _set_aside(top, job, reason, run)


def _set_aside(top: TopProgress, job: TopJob, reason: str, run: Run) -> None:
    run.tops.set_aside = f"{job.step}: {reason}"
    _tell(run, f"{_name(top)} was left for the next run, which goes on with it. {run.tops.set_aside}")


def _reason(outcome: StepResult) -> str:
    return outcome.last_line or "It printed no reason."


def _name(top: TopProgress) -> str:
    return top_label(top.number).capitalize()


def _tell(run: Run, message: str) -> None:
    run.log.warning("%s", message)
    run.notices.append(message)
