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
class StepResult:
    """How a step ended: its exit code, and the last line it printed, which says why when it failed."""

    exit_code: int
    last_line: str = ""

    def reason(self) -> str:
        """What it printed last, ready to end a sentence about it."""
        return f": {self.last_line}" if self.last_line else ". It printed nothing."


@dataclass(frozen=True)
class Step:
    """A command run from `folder`. `name` prefixes its output in the log."""

    name: str
    description: str
    folder: Path
    command: tuple[str, ...]


# Runs a step and returns how it ended: run_step, or a fake in the tests.
RunStep = Callable[[Step, logging.Logger], StepResult]


def compose_step(name: str, description: str, job_folder: str, *args: str) -> Step:
    """A `docker compose` command run from the job's folder. Compose reads the values its compose.yml needs from the
    orchestrator's environment, which holds the .env file's secrets and what the orchestrator passes the jobs."""
    return Step(name, description, REPO_DIR / job_folder, ("docker", "compose", *args))


def job_step(job: str, description: str, *command: str, **env: str) -> Step:
    """One run of a Docker job, whose folder and compose service are both named `job`. Its image is rebuilt first, so
    it runs the current code. A failed build still prints its error. `command`, if given, runs instead of the image's
    own, as in `python scrape_replays.py --check`. `env` sets variables for this run, over the values the job's
    compose file reads from the orchestrator's environment."""
    # The job's output is a pipe, so without PYTHONUNBUFFERED its prints would only arrive when it ends.
    variables = {"PYTHONUNBUFFERED": "1", **env}
    env_args = [arg for name, value in variables.items() for arg in ("-e", f"{name}={value}")]
    return compose_step(job, description, job, "run", "--rm", "--build", "--quiet-build", "-T", *env_args, job,
                        *command)


def renderer_step(description: str, *args: str, name: str = "renderer", script: str = "render_replay.py") -> Step:
    """One run of the renderer's `script`, with the Windows Python of its own virtual environment, as its README runs
    it. `args` are added to its command line."""
    folder = REPO_DIR / "renderer"
    python = folder / ".venv-win" / "Scripts" / "python.exe"
    # Its output is a pipe: -u sends each line as it is printed, and -X utf8 prints player names in any script instead
    # of failing on those that the console's code page lacks.
    return Step(name, description, folder, (str(python), "-X", "utf8", "-u", script, *args))


def run_step(step: Step, log: logging.Logger) -> StepResult:
    """Run the step, log each line it prints, stderr included, as `[name] line`, and return how it ended."""
    log.info("%s.", step.description)
    last_line = ""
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
            last_line = line.strip() or last_line
    return StepResult(process.returncode, last_line)


def stopped(step: Step, result: StepResult) -> RunStopped:
    """The run stopping because `step` failed as `result` says."""
    return RunStopped(f"{step.name} exited with code {result.exit_code}{result.reason()}")


def start_step(step: Step, log: logging.Logger, run: RunStep = run_step) -> StepResult:
    """Run the step with `run` and return how it ended. Raises RunStopped if its command can't start."""
    try:
        return run(step, log)
    except OSError as error:
        raise RunStopped(f"could not run {step.command[0]}: {error}") from error


def run_steps(steps: Iterable[Step], log: logging.Logger, run: RunStep = run_step) -> None:
    """Run the steps in order. Raises RunStopped at the first one that fails, and the steps after it don't run."""
    for step in steps:
        result = start_step(step, log, run)
        if result.exit_code != 0:
            raise stopped(step, result)
