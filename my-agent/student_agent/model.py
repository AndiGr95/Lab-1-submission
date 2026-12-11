"""Local Ollama chat adapter. Standard library only."""

import json
import urllib.error
import urllib.request

MAX_RESPONSE_BYTES = 1_000_000


class ModelError(Exception):
    """The local model could not be reached or returned something unusable."""


class OllamaModel:
    """Callable adapter for Ollama's local chat endpoint.

    `model(messages)` returns the text of the model's reply, which should be one
    JSON object. The loop parses it; nothing here interprets or executes it.
    """

    def __init__(self, model_name, endpoint="http://127.0.0.1:11434/api/chat",
                 timeout=90, num_predict=2048, num_ctx=16384, think=None):
        self.model_name = model_name
        self.endpoint = endpoint
        self.timeout = timeout
        self.num_predict = num_predict
        self.num_ctx = num_ctx
        self.think = think      # None: model default; False: no reasoning phase (qwen3)

    def __call__(self, messages):
        """Return the model's message content as a JSON string."""
        payload = {
            "model": self.model_name,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "stream": False,
            "format": "json",            # ask for one JSON object per turn
            "options": {
                "temperature": 0,
                "num_predict": self.num_predict,   # output limit in tokens
                "num_ctx": self.num_ctx,
            },
        }
        if self.think is not None:
            payload["think"] = self.think
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            detail = error.read(500).decode("utf-8", "replace")
            raise ModelError(f"Ollama answered HTTP {error.code}: {detail}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ModelError(f"cannot reach Ollama at {self.endpoint}: {error}") from error

        if len(raw) > MAX_RESPONSE_BYTES:
            raise ModelError("the model response is larger than the allowed size")
        try:
            content = json.loads(raw.decode("utf-8"))["message"]["content"]
        except (ValueError, KeyError, TypeError) as error:
            raise ModelError("unexpected response format from Ollama") from error
        if not isinstance(content, str):
            raise ModelError("the model returned no text")
        return content
