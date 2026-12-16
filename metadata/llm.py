"""One question to the LLM, which Ollama runs (see llm/README.md)."""

import requests
from pydantic import BaseModel, ValidationError

# Covers loading the model, which the first question after a while waits for.
TIMEOUT_SECONDS = 180
# How long the model stays loaded after a question. Short, so the GPU is free again for the next render.
KEEP_ALIVE = "1m"
# High, so the videos don't all get the same words.
TEMPERATURE = 0.9
# Room for the question and the answer, and the longest answer, in tokens.
CONTEXT_TOKENS = 4096
MAX_ANSWER_TOKENS = 1024


class LlmError(Exception):
    """The LLM gave no answer, or not one of the shape asked for. The message says why."""


def ask[Answer: BaseModel](url: str, model: str, instructions: str, question: str, answer: type[Answer]) -> Answer:
    """What `model` answers to `question`, at the Ollama server `url`, in the shape of `answer`. Raises LlmError if it
    can't be reached or doesn't answer in that shape."""
    body = {
        "model": model,
        "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": question}],
        "format": answer.model_json_schema(),
        "stream": False,
        "think": False,
        "keep_alive": KEEP_ALIVE,
        "options": {"temperature": TEMPERATURE, "num_ctx": CONTEXT_TOKENS, "num_predict": MAX_ANSWER_TOKENS},
    }
    try:
        response = requests.post(f"{url}/api/chat", json=body, timeout=TIMEOUT_SECONDS)
        if not response.ok:
            raise LlmError(f"Ollama answered HTTP {response.status_code}: {response.text.strip()}")
        content = response.json()["message"]["content"]
    except requests.RequestException as error:
        # Its name says what went wrong, such as ConnectionError: its message is long and tells the user nothing more.
        raise LlmError(f"Ollama gave no answer at {url} ({type(error).__name__})") from error
    except (KeyError, TypeError) as error:
        raise LlmError("Ollama's answer has no message.") from error
    try:
        return answer.model_validate_json(content)
    except ValidationError as error:
        raise LlmError(f"{model} did not answer in the shape asked for: {error.error_count()} errors.") from error
