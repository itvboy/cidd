import io
import json
from unittest.mock import patch

from cidd.providers.ollama import OllamaProvider
from cidd.workers.response_schema import WORKER_RESPONSE_SCHEMA


class FakeHTTPResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *args):
        return json.dumps({
            "model": "muse-glimmer",
            "message": {
                "content": '{"schema":"cidd.worker-response/0.2"}'
            },
            "prompt_eval_count": 120,
            "eval_count": 80,
            "total_duration": 1000000,
        }).encode("utf-8")


def test_ollama_sends_structured_schema():
    captured = {}

    def fake_urlopen(request, timeout):
        captured["payload"] = json.loads(request.data)
        return FakeHTTPResponse()

    provider = OllamaProvider(
        response_schema=WORKER_RESPONSE_SCHEMA,
    )

    with patch(
        "cidd.providers.ollama.urlopen",
        side_effect=fake_urlopen,
    ):
        response = provider.generate("system", "user")

    assert captured["payload"]["format"] == WORKER_RESPONSE_SCHEMA
    assert captured["payload"]["stream"] is False
    assert response.input_tokens == 120
    assert response.output_tokens == 80
    assert response.model == "muse-glimmer"


def test_ollama_without_schema_uses_legacy_mode():
    captured = {}

    def fake_urlopen(request, timeout):
        captured["payload"] = json.loads(request.data)
        return FakeHTTPResponse()

    provider = OllamaProvider()

    with patch(
        "cidd.providers.ollama.urlopen",
        side_effect=fake_urlopen,
    ):
        provider.generate("system", "user")

    assert "format" not in captured["payload"]


import pytest

from cidd.providers.factory import create_provider


@pytest.mark.parametrize(
    "done_reason",
    ("stop", "length", None),
)
def test_ollama_preserves_termination_metadata(done_reason):
    captured = {}

    payload = {
        "model": "qwen4:cidd-baseline",
        "message": {
            "content": '{"status":"completed"}',
        },
        "prompt_eval_count": 4172,
        "eval_count": 2438,
        "total_duration": 49000000000,
    }

    if done_reason is not None:
        payload["done_reason"] = done_reason

    def fake_urlopen(request, timeout):
        captured["payload"] = json.loads(request.data)

        return io.BytesIO(
            json.dumps(payload).encode("utf-8")
        )

    provider = create_provider(
        provider="ollama",
        model="qwen4:cidd-baseline",
        response_schema=WORKER_RESPONSE_SCHEMA,
    )

    with patch(
        "cidd.providers.ollama.urlopen",
        side_effect=fake_urlopen,
    ):
        response = provider.generate("system", "user")

    assert response.done_reason == done_reason
    assert response.input_tokens == 4172
    assert response.output_tokens == 2438
    assert response.duration_ns == 49000000000
    assert response.model == "qwen4:cidd-baseline"

    request = captured["payload"]

    assert request["format"] == WORKER_RESPONSE_SCHEMA
    assert request["model"] == "qwen4:cidd-baseline"
    assert request["think"] is False
    assert request["stream"] is False
    assert request["options"]["temperature"] == 0.0
    assert request["options"]["seed"] == 42
    assert request["options"]["top_k"] == 1
    assert request["options"]["num_ctx"] == 16384
    assert "tools" not in request
