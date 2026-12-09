import sys
from pathlib import Path

import pytest

from steps import REPO_DIR, RunStopped, Step, StepResult, compose_step, job_step, renderer_step, run_step, run_steps


def python_step(code: str, folder: Path, name: str = "job") -> Step:
    return Step(name, f"Running {name}", folder, (sys.executable, "-c", code))


def test_run_step_logs_each_line_with_the_step_name_stderr_included(log, caplog, tmp_path):
    code = "import sys; print('first', flush=True); print('second', file=sys.stderr, flush=True)"

    run_step(python_step(code, tmp_path), log)

    assert caplog.messages == ["Running job.", "[job] first", "[job] second"]


def test_run_step_returns_the_exit_code_and_the_last_line_printed(log, tmp_path):
    code = ("import sys; print('working', flush=True); print('Check the token.  ', file=sys.stderr); "
            "print(file=sys.stderr); sys.exit(78)")

    assert run_step(python_step(code, tmp_path), log) == StepResult(78, "Check the token.")
    assert run_step(python_step("pass", tmp_path), log) == StepResult(0, "")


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


def test_job_step_sets_the_variables_given_for_this_run():
    step = job_step("scraper", "Scraping 3 new replays", SCRAPE_COUNT="3")

    assert step.command[4:] == (
        "run", "--rm", "--build", "--quiet-build", "-T", "-e", "PYTHONUNBUFFERED=1", "-e", "SCRAPE_COUNT=3", "scraper",
    )


def test_job_step_runs_the_command_given_instead_of_the_image_one():
    step = job_step("scraper", "Checking the scraper", "python", "scrape_replays.py", "--check")

    assert step.command[4:] == (
        "run", "--rm", "--build", "--quiet-build", "-T", "-e", "PYTHONUNBUFFERED=1", "scraper",
        "python", "scrape_replays.py", "--check",
    )


def test_renderer_step_runs_the_renderer_with_its_windows_python_unbuffered_in_utf8():
    step = renderer_step("Rendering")

    assert step.folder == REPO_DIR / "renderer"
    assert step.command == (
        str(REPO_DIR / "renderer" / ".venv-win" / "Scripts" / "python.exe"), "-X", "utf8", "-u", "render_replay.py",
    )


def test_renderer_step_adds_the_arguments_given():
    assert renderer_step("Checking the renderer", "--check").command[-2:] == ("render_replay.py", "--check")


def test_run_steps_runs_every_step_in_order(log, caplog, tmp_path):
    steps = [python_step("print(1)", tmp_path, "first"), python_step("print(2)", tmp_path, "second")]

    run_steps(steps, log)

    assert caplog.messages == ["Running first.", "[first] 1", "Running second.", "[second] 2"]


def test_run_steps_stops_at_the_first_failing_step(log, tmp_path):
    skipped = tmp_path / "skipped"
    steps = [
        python_step("pass", tmp_path, "first"),
        python_step("import sys; sys.exit(2)", tmp_path, "second"),
        python_step(f"open({str(skipped)!r}, 'w').close()", tmp_path, "third"),
    ]

    with pytest.raises(RunStopped, match=r"^second exited with code 2\. It printed nothing\.$"):
        run_steps(steps, log)
    assert not skipped.exists()


def test_run_steps_stops_with_the_last_line_the_failing_step_printed(log, tmp_path):
    steps = [python_step("import sys; sys.exit('Docker is not running.')", tmp_path, "db")]

    with pytest.raises(RunStopped, match=r"^db exited with code 1: Docker is not running\.$"):
        run_steps(steps, log)


def test_run_steps_stops_when_a_command_cannot_start(log, tmp_path):
    steps = [Step("missing", "Running missing", tmp_path, ("autohighlights-no-such-command",))]

    with pytest.raises(RunStopped, match=r"^could not run autohighlights-no-such-command: "):
        run_steps(steps, log)
