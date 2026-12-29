"""Make sure everything a run needs is ready before it starts: Docker, the LLM, then each job's own check of its
settings and of the services it uses. A job checks itself when run with --check, without taking a match."""

from collections.abc import Sequence

from autohighlights_common.jobs import counted

from stages import Run, list_problems, run_job
from steps import (
    REPO_DIR,
    RunStopped,
    Step,
    compose_step,
    job_step,
    renderer_step,
    run_steps,
    start_step,
    stopped,
)

CHECK = "--check"
DOCKER = Step("docker", "Checking that Docker is running", REPO_DIR,
              ("docker", "version", "--format", "{{.Server.Version}}"))
# Ollama, then the model of metadata.llm.model in settings.toml, which is downloaded the first time.
LLM = (
    compose_step("ollama", "Starting Ollama", "llm", "up", "--detach", "--wait", "ollama"),
    compose_step("model", "Making sure the LLM's model is downloaded", "llm", "run", "--rm", "-T", "model"),
)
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


def start_llm(run: Run, required: bool) -> None:
    """Start the LLM the metadata job asks for titles and descriptions. If it can't start, raises RunStopped if it is
    `required`, and otherwise adds it to what to tell the user: the metadata job then uses the phrases of the
    settings."""
    try:
        run_steps(LLM, run.log, run.execute)
    except RunStopped as error:
        if required:
            raise
        problem = f"The LLM can't start, so the titles and descriptions come from settings.toml: {error}"
        list_problems("Warning", [problem], run)


def check_ready(run: Run, checks: Sequence[Step] = CHECKS, llm_required: bool = False) -> None:
    """Start the LLM, then run each job's check, every one of them even once one fails. A check that fails with a
    temporary error runs again after a wait, as a job does. Each problem found is logged and added to what to tell the
    user. Raises RunStopped if any check failed, or if the LLM is `llm_required` and can't start."""
    problems = []
    try:
        start_llm(run, llm_required)
    except RunStopped as error:
        problems.append(str(error))
    run_checks(run, checks, problems)


def run_checks(run: Run, checks: Sequence[Step], problems: Sequence[str] = ()) -> None:
    """Run each check, as `check_ready` does after it started the LLM, which left `problems`."""
    problems = list(problems)
    for step in checks:
        try:
            result = run_job(step, run)
            if result.exit_code != 0:
                problems.append(str(stopped(step, result)))
        except RunStopped as error:
            problems.append(str(error))
    if problems:
        list_problems("Not ready", problems, run)
        each = "it says" if len(problems) == 1 else "each says"
        raise RunStopped(f"{counted(len(problems), 'check')} failed. Fix what {each}, then try again.")
    run.log.info("Everything is ready to run.")
