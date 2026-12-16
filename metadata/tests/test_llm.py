import json

import pytest
import requests
from pydantic import BaseModel

from llm import LlmError, ask


class Reply(BaseModel):
    title: str


def answering(monkeypatch, status: int, body: object) -> list[tuple[str, dict]]:
    """Makes Ollama answer `body`, and returns the questions it gets, as each one's URL and JSON."""
    asked = []

    def post(url: str, json: dict, timeout: float) -> requests.Response:
        asked.append((url, json))
        return response(status, body)

    monkeypatch.setattr(requests, "post", post)
    return asked


def response(status: int, body: object) -> requests.Response:
    answer = requests.Response()
    answer.status_code = status
    answer._content = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    return answer


def ask_for_a_reply() -> Reply:
    return ask("http://ollama:11434", "gemma4:e4b", "Write titles.", "A match.", Reply)


def test_asks_for_the_shape_of_the_answer_and_reads_it(monkeypatch):
    asked = answering(monkeypatch, 200, {"message": {"content": '{"title": "Hola"}'}})

    assert ask_for_a_reply() == Reply(title="Hola")
    (url, body), = asked
    assert url == "http://ollama:11434/api/chat"
    assert body["model"] == "gemma4:e4b"
    assert body["format"] == Reply.model_json_schema()
    assert [message["content"] for message in body["messages"]] == ["Write titles.", "A match."]
    assert (body["stream"], body["think"]) == (False, False)


@pytest.mark.parametrize(("status", "body", "error"), [
    (404, '{"error":"model \'gemma4:e4b\' not found"}', "HTTP 404: .*not found"),
    (200, "not JSON", r"gave no answer at http://ollama:11434 \(JSONDecodeError\)"),
    (200, {"done": True}, "has no message"),
    (200, {"message": {"content": '{"title": "Cut of'}}, "did not answer in the shape asked for"),
    (200, {"message": {"content": "{}"}}, "did not answer in the shape asked for"),
])
def test_raises_when_the_answer_can_t_be_used(monkeypatch, status, body, error):
    answering(monkeypatch, status, body)

    with pytest.raises(LlmError, match=error):
        ask_for_a_reply()


def test_raises_when_ollama_can_t_be_reached(monkeypatch):
    def refuse(*_, **__):
        raise requests.ConnectionError("Connection refused")

    monkeypatch.setattr(requests, "post", refuse)

    with pytest.raises(LlmError, match=r"^Ollama gave no answer at http://ollama:11434 \(ConnectionError\)$"):
        ask_for_a_reply()
