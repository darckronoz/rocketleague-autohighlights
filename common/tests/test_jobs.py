import psycopg
import pytest
import requests

from autohighlights_common.jobs import (
    ORCHESTRATOR_HINT,
    TOKEN_HINT,
    JobExit,
    check_writable,
    counted,
    exit_job,
    exit_on_error,
    is_temporary_http_status,
    parse_job_arguments,
    require_env,
    shorts_to_skip,
)


def http_error(status: int, body: bytes = b"") -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    response._content = body
    return requests.HTTPError(response=response)


def exit_code_and_message(error: BaseException, capsys) -> tuple[int, str]:
    with pytest.raises(SystemExit) as exited, exit_on_error():
        raise error
    return exited.value.code, capsys.readouterr().err.strip()


def test_exit_job_prints_the_message_to_stderr_and_exits_with_the_code(capsys):
    with pytest.raises(SystemExit) as exited:
        exit_job(JobExit.SETUP, "Check the setting.")

    assert exited.value.code == JobExit.SETUP == 78
    assert capsys.readouterr().err == "Check the setting.\n"


def test_require_env_exits_with_setup_when_the_setting_is_blank(monkeypatch, capsys):
    monkeypatch.setenv("SOME_SETTING", "  ")

    with pytest.raises(SystemExit) as exited:
        require_env("SOME_SETTING")

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.strip() == "SOME_SETTING is not set. Add it to the .env file at the repo root."


def test_require_env_says_where_a_value_the_orchestrator_sets_comes_from(monkeypatch, capsys):
    monkeypatch.delenv("SOME_FOLDER", raising=False)

    with pytest.raises(SystemExit) as exited:
        require_env("SOME_FOLDER", ORCHESTRATOR_HINT)

    assert exited.value.code == JobExit.SETUP
    assert capsys.readouterr().err.strip() == f"SOME_FOLDER is not set. {ORCHESTRATOR_HINT}"


def test_parse_job_arguments_reads_the_check_flag():
    assert parse_job_arguments("A job.", ["--check"]).check is True
    assert parse_job_arguments("A job.", []).check is False


def test_parse_job_arguments_reads_the_shorts_only_flag_of_a_job_that_has_it(capsys):
    assert parse_job_arguments("A job.", ["--shorts-only"], shorts_only=True).shorts_only is True
    assert parse_job_arguments("A job.", ["--check"], shorts_only=True).shorts_only is False
    with pytest.raises(SystemExit):
        parse_job_arguments("A job.", ["--shorts-only"])

    assert "unrecognized arguments: --shorts-only" in capsys.readouterr().err


def test_parse_job_arguments_exits_with_usage_on_an_unknown_argument(capsys):
    with pytest.raises(SystemExit) as exited:
        parse_job_arguments("A job.", ["--videos"])

    assert exited.value.code == 2
    assert "unrecognized arguments: --videos" in capsys.readouterr().err


@pytest.mark.parametrize(("status", "temporary"), [(429, True), (500, True), (503, True), (400, False), (401, False),
                                                   (403, False), (404, False)])
def test_is_temporary_http_status(status, temporary):
    assert is_temporary_http_status(status) is temporary


@pytest.mark.parametrize(("status", "code"), [(503, JobExit.TEMPORARY), (429, JobExit.TEMPORARY),
                                              (403, JobExit.SETUP)])
def test_exit_on_error_sorts_http_errors_by_status(status, code, capsys):
    assert exit_code_and_message(http_error(status, b"busy"), capsys) == (code, f"ballchasing API error: {status} busy")


def test_exit_on_error_points_at_the_token_when_ballchasing_refuses_it(capsys):
    body = b'{"chat":{"Imp":"Sorry","YOU":"Centering"},"error":"invalid API key","request_id":"B537460D"}'

    code, message = exit_code_and_message(http_error(401, body), capsys)

    assert code == JobExit.SETUP
    assert message == f"ballchasing API error: 401 invalid API key. {TOKEN_HINT}"


@pytest.mark.parametrize("body", [b"Too Many Requests", b'{"chat":{}}', b"[]"])
def test_exit_on_error_shows_the_whole_answer_when_it_has_no_error(body, capsys):
    assert exit_code_and_message(http_error(429, body), capsys)[1] == f"ballchasing API error: 429 {body.decode()}"


@pytest.mark.parametrize("error", [requests.ConnectionError("refused"), requests.Timeout("timed out")])
def test_exit_on_error_treats_a_failed_request_as_temporary(error, capsys):
    code, message = exit_code_and_message(error, capsys)

    assert code == JobExit.TEMPORARY
    assert message.startswith("Request to ballchasing failed: ")


@pytest.mark.parametrize(("error", "message"), [
    (psycopg.OperationalError("connection refused"), "Database error: connection refused"),
    (OSError(28, "No space left on device"), "File error: [Errno 28] No space left on device"),
])
def test_exit_on_error_treats_db_and_file_errors_as_setup(error, message, capsys):
    assert exit_code_and_message(error, capsys) == (JobExit.SETUP, message)


def test_exit_on_error_lets_other_errors_through():
    with pytest.raises(KeyError), exit_on_error():
        raise KeyError("id")


@pytest.mark.parametrize(("count", "noun", "plural", "text"), [
    (1, "video", None, "1 video"),
    (2, "video", None, "2 videos"),
    (0, "match", "matches", "0 matches"),
    (1, "match", "matches", "1 match"),
])
def test_counted_gives_the_noun_plural_unless_the_count_is_1(count, noun, plural, text):
    assert counted(count, noun, plural) == text


def test_a_writable_folder_passes_the_check(tmp_path):
    check_writable(tmp_path, "folders.shorts")


def test_a_missing_folder_stops_the_job_with_the_setting_to_check(tmp_path, capsys):
    with pytest.raises(SystemExit) as exited:
        check_writable(tmp_path / "missing", "folders.shorts")

    assert exited.value.code == JobExit.SETUP
    assert "is not a folder this job can write to. Check folders.shorts in settings.toml." in capsys.readouterr().err


@pytest.mark.parametrize(("value", "expected"), [("", set()), ("7", {7}), ("7,12", {7, 12})])
def test_the_shorts_to_skip_come_from_the_environment(monkeypatch, value, expected):
    monkeypatch.setenv("SKIP_SHORTS", value)
    assert shorts_to_skip() == expected


def test_there_is_no_short_to_skip_without_the_variable(monkeypatch):
    monkeypatch.delenv("SKIP_SHORTS", raising=False)
    assert shorts_to_skip() == set()


def test_shorts_to_skip_that_are_no_ids_stop_the_job_with_setup(monkeypatch, capsys):
    monkeypatch.setenv("SKIP_SHORTS", "7,x")

    with pytest.raises(SystemExit) as exited:
        shorts_to_skip()

    assert exited.value.code == JobExit.SETUP
    assert "SKIP_SHORTS must be the IDs of shorts separated by commas, not '7,x'." in capsys.readouterr().err
