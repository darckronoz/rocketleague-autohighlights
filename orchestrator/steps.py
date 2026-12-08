"""The pipeline's steps: commands run from a job's folder, with their output streamed into the run's log."""

import logging
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent


class RunStopped(Exception):
    """The run can't go on: a step failed, or a job failed without changing the DB. The message says why."""


@dataclass(frozen=True)
class Step:
    """A command run from `folder`. `name` prefixes its output in the log."""

    name: str
    description: str
    folder: Path
    command: tuple[str, ...]


# Runs a step and returns its exit code: run_step, or a fake in the tests.
RunStep = Callable[[Step, logging.Logger], int]


def compose_step(name: str, description: str, job_folder: str, *args: str) -> Step:
    """A `docker compose` command run from the job's folder with the repo's .env, as the jobs' READMEs run them, so
    the `*_HOST_DIR` paths resolve the same way."""
    return Step(name, description, REPO_DIR / job_folder, ("docker", "compose", "--env-file", "../.env", *args))


def job_step(job: str, description: str) -> Step:
    """One run of a Docker job, whose folder and compose service are both named `job`. Its image is rebuilt first, so
    it runs the current code. A failed build still prints its error."""
    # The job's output is a pipe, so without PYTHONUNBUFFERED its prints would only arrive when it ends.
    return compose_step(job, description, job,
                        "run", "--rm", "--build", "--quiet-build", "-T", "-e", "PYTHONUNBUFFERED=1", job)


def renderer_step(description: str) -> Step:
    """One run of the renderer, with the Windows Python of its own virtual environment, as its README runs it."""
    folder = REPO_DIR / "renderer"
    python = folder / ".venv-win" / "Scripts" / "python.exe"
    # Its output is a pipe: -u sends each line as it is printed, and -X utf8 prints player names in any script instead
    # of failing on those that the console's code page lacks.
    return Step("renderer", description, folder, (str(python), "-X", "utf8", "-u", "render_replay.py"))


def run_step(step: Step, log: logging.Logger) -> int:
    """Run the step, log each line it prints, stderr included, as `[name] line`, and return its exit code."""
    log.info("%s.", step.description)
    with subprocess.Popen(
        step.command,
        cwd=step.folder,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ) as process:
        for line in process.stdout:
            log.info("[%s] %s", step.name, line.rstrip())
    return process.returncode


def start_step(step: Step, log: logging.Logger, run: RunStep = run_step) -> int:
    """Run the step with `run` and return its exit code. Raises RunStopped if its command can't start."""
    try:
        return run(step, log)
    except OSError as error:
        raise RunStopped(f"could not run {step.command[0]}: {error}") from error


def run_steps(steps: Iterable[Step], log: logging.Logger, run: RunStep = run_step) -> None:
    """Run the steps in order. Raises RunStopped at the first one that fails, and the steps after it don't run."""
    for step in steps:
        exit_code = start_step(step, log, run)
        if exit_code != 0:
            raise RunStopped(f"{step.name} exited with code {exit_code}.")
