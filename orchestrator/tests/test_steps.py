import logging
import sys
from pathlib import Path

import pytest

from steps import REPO_DIR, Step, compose_step, job_step, renderer_step, run_step

LOGGER = "test-steps"


def python_step(code: str, folder: Path) -> Step:
    return Step("job", "Running the job", folder, (sys.executable, "-c", code))


@pytest.fixture
def log(caplog) -> logging.Logger:
    caplog.set_level(logging.INFO, logger=LOGGER)
    return logging.getLogger(LOGGER)


def test_run_step_logs_each_line_with_the_step_name_stderr_included(log, caplog, tmp_path):
    code = "import sys; print('first', flush=True); print('second', file=sys.stderr, flush=True)"

    run_step(python_step(code, tmp_path), log)

    assert caplog.messages == ["Running the job.", "[job] first", "[job] second"]


def test_run_step_returns_the_exit_code(log, tmp_path):
    assert run_step(python_step("import sys; sys.exit(3)", tmp_path), log) == 3
    assert run_step(python_step("pass", tmp_path), log) == 0


def test_run_step_replaces_bytes_that_are_not_utf8(log, caplog, tmp_path):
    run_step(python_step(r"import sys; sys.stdout.buffer.write(b'bad \xff byte\n')", tmp_path), log)

    assert caplog.messages[-1] == "[job] bad � byte"


def test_run_step_runs_in_the_step_folder(log, caplog, tmp_path):
    run_step(python_step("import os; print(os.getcwd())", tmp_path), log)

    assert caplog.messages[-1] == f"[job] {tmp_path}"


def test_compose_step_runs_compose_from_the_job_folder_with_the_repo_env_file():
    step = compose_step("scraper", "Scraping new replays", "scraper", "run", "--rm", "scraper")

    assert step == Step(
        "scraper",
        "Scraping new replays",
        REPO_DIR / "scraper",
        ("docker", "compose", "--env-file", "../.env", "run", "--rm", "scraper"),
    )


def test_job_step_runs_the_job_service_once_on_a_fresh_build_with_unbuffered_output():
    step = job_step("scraper", "Scraping new replays")

    assert step.folder == REPO_DIR / "scraper"
    assert step.command[4:] == (
        "run", "--rm", "--build", "--quiet-build", "-T", "-e", "PYTHONUNBUFFERED=1", "scraper",
    )


def test_renderer_step_runs_the_renderer_with_its_windows_python_unbuffered_in_utf8():
    step = renderer_step("Rendering")

    assert step.folder == REPO_DIR / "renderer"
    assert step.command == (
        str(REPO_DIR / "renderer" / ".venv-win" / "Scripts" / "python.exe"), "-X", "utf8", "-u", "render_replay.py",
    )
