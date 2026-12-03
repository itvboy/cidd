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
