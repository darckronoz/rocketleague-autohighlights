import logging
import re
import sys
from datetime import date
from pathlib import Path

import pytest

from run_pipeline import PIPELINE, log_file, open_log, run_pipeline
from steps import Step

LOGGER = "test-run-pipeline"
DAY = date(2026, 12, 5)


def python_step(name: str, code: str, folder: Path) -> Step:
    return Step(name, f"Running {name}", folder, (sys.executable, "-c", code))


@pytest.fixture
def log(caplog) -> logging.Logger:
    caplog.set_level(logging.INFO, logger=LOGGER)
    return logging.getLogger(LOGGER)


def test_run_pipeline_runs_every_step_in_order(log, caplog, tmp_path):
    steps = [python_step("first", "print(1)", tmp_path), python_step("second", "print(2)", tmp_path)]

    assert run_pipeline(steps, log)
    assert caplog.messages == ["Running first.", "[first] 1", "Running second.", "[second] 2"]


def test_run_pipeline_stops_at_the_first_failing_step(log, caplog, tmp_path):
    skipped = tmp_path / "skipped"
    steps = [
        python_step("first", "pass", tmp_path),
        python_step("second", "import sys; sys.exit(2)", tmp_path),
        python_step("third", f"open({str(skipped)!r}, 'w').close()", tmp_path),
    ]

    assert not run_pipeline(steps, log)
    assert not skipped.exists()
    assert caplog.messages[-1] == "Run stopped: second exited with code 2."


def test_run_pipeline_stops_when_a_command_cannot_start(log, caplog, tmp_path):
    steps = [Step("missing", "Running missing", tmp_path, ("autohighlights-no-such-command",))]

    assert not run_pipeline(steps, log)
    assert caplog.messages[-1].startswith("Run stopped: could not run autohighlights-no-such-command: ")


def test_open_log_creates_the_folder_and_appends_each_run_to_the_day_file(tmp_path, capsys):
    folder = tmp_path / "logs"

    with open_log(folder, DAY) as log:
        log.info("first run")
    with open_log(folder, DAY) as log:
        log.info("second run ñ")

    lines = log_file(folder, DAY).read_text(encoding="utf-8").splitlines()
    assert log_file(folder, DAY).name == "orchestrator-2026-12-05.log"
    assert [line.split(" ", 2)[2] for line in lines] == ["first run", "second run ñ"]
    assert all(re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", line) for line in lines)
    assert capsys.readouterr().out.splitlines()[-1].endswith("second run ñ")


def test_pipeline_starts_the_db_and_migrates_it_before_scraping():
    assert [step.name for step in PIPELINE] == ["db", "migrate", "scraper"]
