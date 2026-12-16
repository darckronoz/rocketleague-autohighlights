import json
import re

import pytest

from autohighlights_common.jobs import JobExit

from fakes import FakeJobs, FakeMatches, exits, fake_run
from readiness import CHECK, CHECKS, check_docker, check_ready, start_llm
from steps import RunStopped, StepResult

CHECKED = [f"{job} {CHECK}" for job in
           ("scraper", "downloader", "renderer", "editor", "metadata", "uploader", "cleaner")]
LLM_CALLS = ["ollama", "model"]
NO_GPU = "nvidia-container-cli: initialization error"
OBS_CLOSED = "Cannot connect to OBS on port 4455. Is OBS open?"
SIGN_IN_FAILED = "YouTube sign-in failed: invalid_grant: Token has been expired or revoked."


def test_each_docker_job_check_runs_the_command_of_its_image_with_check():
    for step in CHECKS:
        if step.name == "renderer":
            continue
        dockerfile = (step.folder / "Dockerfile").read_text(encoding="utf-8")
        command = json.loads(re.search(r"^CMD (.+)$", dockerfile, re.MULTILINE)[1])
        assert step.command[-len(command) - 1:] == (*command, CHECK)


def test_check_docker_passes_when_docker_answers(log):
    jobs = FakeJobs(FakeMatches(), docker=[exits(0, "29.1.2")])

    check_docker(fake_run(log, jobs))

    assert jobs.calls == ["docker"]


def test_check_docker_stops_the_run_with_what_docker_says(log):
    jobs = FakeJobs(FakeMatches(), docker=[exits(1, "error during connect: the Docker engine is not running")])

    with pytest.raises(RunStopped) as stopped:
        check_docker(fake_run(log, jobs))

    assert str(stopped.value) == ("Docker is not running. Start Docker Desktop, then try again. Docker says: error "
                                  "during connect: the Docker engine is not running")


def test_check_docker_stops_the_run_when_docker_prints_nothing(log):
    jobs = FakeJobs(FakeMatches(), docker=[exits(1)])

    with pytest.raises(RunStopped, match=r"^Docker is not running\. Start Docker Desktop, then try again\.$"):
        check_docker(fake_run(log, jobs))


def test_start_llm_warns_and_goes_on_when_it_is_not_required(log, caplog):
    jobs = FakeJobs(FakeMatches(), ollama=[exits(1, NO_GPU)])
    run = fake_run(log, jobs)

    start_llm(run, required=False)

    assert jobs.calls == ["ollama"]
    assert run.notices == ["Warning: The LLM can't start, so the titles and descriptions come from settings.toml: "
                           f"ollama exited with code 1: {NO_GPU}"]
    assert caplog.messages[-1] == run.notices[0]


def test_start_llm_stops_when_it_is_required(log):
    run = fake_run(log, FakeJobs(FakeMatches(), model=[exits(1, "Error: pull model manifest: file does not exist")]))

    with pytest.raises(RunStopped, match=r"^model exited with code 1: Error: pull model manifest"):
        start_llm(run, required=True)

    assert run.notices == []


def test_check_ready_goes_on_without_the_llm(log, caplog):
    jobs = FakeJobs(FakeMatches(), ollama=[exits(1, NO_GPU)])
    run = fake_run(log, jobs)

    check_ready(run)

    assert jobs.calls == ["ollama", *CHECKED]
    assert len(run.notices) == 1
    assert caplog.messages[-1] == "Everything is ready to run."


def test_check_ready_counts_the_llm_as_a_problem_when_it_is_required(log):
    jobs = FakeJobs(FakeMatches(), ollama=[exits(1, NO_GPU)])
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped, match=r"^1 check failed\."):
        check_ready(run, llm_required=True)

    assert jobs.calls == ["ollama", *CHECKED]
    assert run.notices == [f"Not ready: ollama exited with code 1: {NO_GPU}"]


def test_check_ready_checks_every_job_in_the_order_of_the_pipeline(log, caplog):
    jobs = FakeJobs(FakeMatches())
    run = fake_run(log, jobs)

    check_ready(run)

    assert jobs.calls == [*LLM_CALLS, *CHECKED]
    assert run.notices == []
    assert caplog.messages[-1] == "Everything is ready to run."


def test_check_ready_checks_every_job_even_after_one_fails_and_lists_every_problem(log, caplog):
    jobs = FakeJobs(FakeMatches(), checks={
        "renderer": [exits(JobExit.NEEDS_USER, OBS_CLOSED)],
        "uploader": [exits(JobExit.SETUP, SIGN_IN_FAILED)],
    })
    run = fake_run(log, jobs)

    with pytest.raises(RunStopped, match=r"^2 checks failed\. Fix what each says, then try again\.$"):
        check_ready(run)

    assert jobs.calls == [*LLM_CALLS, *CHECKED]
    problems = [f"renderer exited with code 79: {OBS_CLOSED}", f"uploader exited with code 78: {SIGN_IN_FAILED}"]
    assert run.notices == [f"Not ready: {problem}" for problem in problems]
    assert [f"Not ready: {problem}" for problem in problems] == [
        message for message in caplog.messages if message.startswith("Not ready: ")]
    assert "Everything is ready to run." not in caplog.messages


def test_check_ready_says_what_to_fix_when_one_check_fails(log):
    jobs = FakeJobs(FakeMatches(), checks={"metadata": [exits(JobExit.SETUP, "SSL badge not found.")]})

    with pytest.raises(RunStopped, match=r"^1 check failed\. Fix what it says, then try again\.$"):
        check_ready(fake_run(log, jobs))


def test_check_ready_runs_a_check_again_after_a_temporary_error(log):
    jobs = FakeJobs(FakeMatches(), checks={"scraper": [exits(JobExit.TEMPORARY, "Request to ballchasing failed.")]})
    waits = []
    run = fake_run(log, jobs, waits=waits)

    check_ready(run)

    assert jobs.calls == [*LLM_CALLS, CHECKED[0], *CHECKED]
    assert waits == [30.0]
    assert run.notices == []


def test_check_ready_counts_a_check_that_keeps_failing_with_a_temporary_error_as_a_problem(log):
    failed = exits(JobExit.TEMPORARY, "Request to ballchasing failed.")
    jobs = FakeJobs(FakeMatches(), checks={"scraper": [failed] * 4})
    waits = []
    run = fake_run(log, jobs, waits=waits)

    with pytest.raises(RunStopped, match=r"^1 check failed\."):
        check_ready(run)

    assert waits == [30.0, 60.0, 120.0]
    assert jobs.calls == LLM_CALLS + [CHECKED[0]] * 4 + CHECKED[1:]
    assert run.notices == [
        "Not ready: scraper failed with a temporary error 4 times in a row: Request to ballchasing failed."]


def test_check_ready_counts_a_check_whose_command_cannot_start_as_a_problem(log):
    jobs = FakeJobs(FakeMatches())

    def execute(step, step_log) -> StepResult:
        if step.name == "renderer":
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return jobs(step, step_log)

    run = fake_run(log, jobs)
    run.execute = execute

    with pytest.raises(RunStopped, match=r"^1 check failed\."):
        check_ready(run)

    assert jobs.calls == LLM_CALLS + [call for call in CHECKED if not call.startswith("renderer")]
    [notice] = run.notices
    assert notice.startswith("Not ready: could not run ")
    assert "renderer" in notice
