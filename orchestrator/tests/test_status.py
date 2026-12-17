import os
from datetime import datetime, timedelta, timezone

import pytest

import status
from popups import Answer, Buttons
from status import Progress, RunStatus, read_result, read_status, status_file
from steps import REPO_DIR, Step, StepResult

NOW = datetime(2026, 12, 9, 9, 30, tzinfo=timezone(timedelta(hours=-5)))
STEP = Step("renderer", "Rendering match 2 of 5: 0b7d3f61-2c9e-4a85-b4f0-7e1d6a2c9b38 of video 12 (tom)", REPO_DIR, ("python",))


@pytest.fixture
def path(tmp_path):
    return status_file(tmp_path)


def progress_at(path, log=None) -> Progress:
    return Progress(path, log, clock=lambda: NOW)


def test_the_status_file_is_in_the_logs_folder(tmp_path):
    assert status_file(tmp_path) == tmp_path / "orchestrator-status.json"


def test_progress_writes_the_status_from_start_to_end(path, log):
    progress = progress_at(path)
    made = [0]

    progress.start("run", videos=3, made=lambda: made[0])
    assert read_status(path) == RunStatus(pid=os.getpid(), mode="run", started_at=NOW, videos=3, videos_made=0)

    progress.batch(2)
    made[0] = 1
    seen = []
    result = progress.track_steps(lambda step, _: seen.append(read_status(path)) or StepResult(0))(STEP, log)

    assert result == StepResult(0)
    assert seen == [RunStatus(pid=os.getpid(), mode="run", started_at=NOW, videos=3, videos_made=1, batch=2,
                              step=STEP.description, step_started_at=NOW)]

    progress.end()
    assert not path.exists()


def test_progress_writes_nothing_before_it_starts(path, log):
    progress = progress_at(path)

    progress.batch(1)
    progress.track_steps(lambda step, _: StepResult(0))(STEP, log)
    progress.track_questions(lambda *_: Answer.YES)("Fixed?", Buttons.YES_NO, timedelta(minutes=5))
    progress.end()

    assert not path.exists()


def test_progress_says_which_job_a_job_or_its_check_runs(path):
    progress_at(path).start("check", job="editor")

    assert read_status(path) == RunStatus(pid=os.getpid(), mode="check", job="editor", started_at=NOW)


def test_progress_records_the_question_while_the_pop_up_waits_for_an_answer(path):
    progress = progress_at(path)
    progress.start("run", videos=1)
    seen = []

    def ask(text, buttons, timeout):
        seen.append(read_status(path).question)
        return Answer.TRY_AGAIN

    answer = progress.track_questions(ask)("The renderer needs you.", Buttons.CANCEL_TRY_CONTINUE, timedelta(minutes=5))

    assert answer == Answer.TRY_AGAIN
    assert seen == ["The renderer needs you."]
    assert read_status(path).question is None


def test_progress_clears_the_question_when_the_pop_up_fails(path):
    progress = progress_at(path)
    progress.start("run", videos=1)

    def ask(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        progress.track_questions(ask)("Fixed?", Buttons.YES_NO, timedelta(minutes=5))

    assert read_status(path).question is None


def test_progress_without_a_path_only_passes_the_steps_and_questions_on(tmp_path, log):
    progress = Progress()

    progress.start("run", videos=1)
    assert progress.track_steps(lambda step, _: StepResult(3, step.name))(STEP, log) == StepResult(3, "renderer")
    assert progress.track_questions(lambda *_: None)("Fixed?", Buttons.YES_NO, timedelta(minutes=5)) is None
    progress.end()

    assert list(tmp_path.iterdir()) == []


def test_a_status_that_cannot_be_written_is_logged_and_the_run_goes_on(tmp_path, log, caplog):
    progress = progress_at(tmp_path / "missing" / "orchestrator-status.json", log)

    progress.start("run", videos=1)
    result = progress.track_steps(lambda step, _: StepResult(0))(STEP, log)

    assert result == StepResult(0)
    assert caplog.messages
    assert all(message.startswith("Could not update the status file for the UI: ") for message in caplog.messages)


def test_progress_tries_again_while_another_process_reads_the_file(path, monkeypatch):
    replace = os.replace
    refusals = [PermissionError("in use"), PermissionError("in use")]
    waits = []

    def busy_replace(source, target):
        if refusals:
            raise refusals.pop(0)
        replace(source, target)

    monkeypatch.setattr(status.os, "replace", busy_replace)
    monkeypatch.setattr(status.time, "sleep", waits.append)

    progress_at(path).start("run", videos=1)

    assert read_status(path).videos == 1
    assert waits == [status.REPLACE_RETRY_SECONDS] * 2


def test_read_status_is_none_without_a_file_or_with_one_it_cannot_read(path):
    assert read_status(path) is None

    path.write_text("{", encoding="utf-8")
    assert read_status(path) is None


def test_end_removes_the_file_once_and_logs_when_it_cannot(path, log, caplog, monkeypatch):
    progress = progress_at(path, log)
    progress.start("job", job="editor")

    def refuse(self, missing_ok=False):
        raise PermissionError("in use")

    monkeypatch.setattr(type(path), "unlink", refuse)
    progress.end()
    progress.end()

    assert caplog.messages == ["Could not update the status file for the UI: in use"]


def test_read_result_is_none_without_a_file_or_with_one_it_cannot_read(tmp_path):
    path = tmp_path / "result.json"
    assert read_result(path) is None

    path.write_text("", encoding="utf-8")
    assert read_result(path) is None
