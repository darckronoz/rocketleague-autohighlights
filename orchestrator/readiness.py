"""Make sure everything a run needs is ready before it starts: Docker, then each job's own check of its settings and
of the services it uses. A job checks itself when run with --check, without taking a match."""

from collections.abc import Sequence

from stages import Run, counted, run_job
from steps import REPO_DIR, RunStopped, Step, job_step, renderer_step, start_step, stopped

CHECK = "--check"
DOCKER = Step("docker", "Checking that Docker is running", REPO_DIR,
              ("docker", "version", "--format", "{{.Server.Version}}"))
# In the order of the pipeline. Each check ends at the first problem it finds, as its job would.
CHECKS = (
    job_step("scraper", "Checking the scraper", "python", "scrape_replays.py", CHECK),
    job_step("downloader", "Checking the downloader", "python", "download_replay.py", CHECK),
    renderer_step("Checking the renderer", CHECK),
    job_step("editor", "Checking the editor", "python", "edit_video.py", CHECK),
    job_step("metadata", "Checking the metadata job", "python", "create_metadata.py", CHECK),
    job_step("uploader", "Checking the uploader", "python", "upload_video.py", CHECK),
    job_step("cleaner", "Checking the cleaner", "python", "clean_files.py", CHECK),
)


def check_docker(run: Run) -> None:
    """Raises RunStopped if Docker can't be reached: the DB and every job but the renderer run in it."""
    result = start_step(DOCKER, run.log, run.execute)
    if result.exit_code != 0:
        says = f" Docker says: {result.last_line}" if result.last_line else ""
        raise RunStopped(f"Docker is not running. Start Docker Desktop, then try again.{says}")


def check_ready(run: Run, checks: Sequence[Step] = CHECKS) -> None:
    """Run each job's check, every one of them even once one fails. A check that fails with a temporary error runs
    again after a wait, as a job does. Each problem found is logged and added to what to tell the user. Raises
    RunStopped if any check failed."""
    problems = 0
    for step in checks:
        try:
            result = run_job(step, run)
            problem = str(stopped(step, result)) if result.exit_code != 0 else None
        except RunStopped as error:
            problem = str(error)
        if problem:
            problems += 1
            run.log.warning("Not ready: %s", problem)
            run.notices.append(f"Not ready: {problem}")
    if problems:
        each = "it says" if problems == 1 else "each says"
        raise RunStopped(f"{counted(problems, 'check')} failed. Fix what {each}, then try again.")
    run.log.info("Everything is ready to run.")
