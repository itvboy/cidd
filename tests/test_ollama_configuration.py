import io
import json
from unittest.mock import patch

from cidd.providers.factory import create_provider
from cidd.workers.response_schema import WORKER_RESPONSE_SCHEMA


def capture_payload(provider):
    response = {"message": {"content": "{}", "thinking": "private reasoning"}}
    with patch("cidd.providers.ollama.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as mock:
        result = provider.generate("system", "user")
        return json.loads(mock.call_args.args[0].data), result


def test_configurable_inference_options():
    provider = create_provider(model="qwen4", think=True, temperature=0.2,
                               seed=17, top_k=5, num_ctx=32768)
    payload, result = capture_payload(provider)
    assert payload["think"] is True
    assert payload["options"] == {"temperature": 0.2, "seed": 17, "top_k": 5, "num_ctx": 32768}
    assert result.content == "{}"


def test_reasoning_preserves_schema_and_default_settings():
    provider = create_provider(model="qwen4", think=True, response_schema=WORKER_RESPONSE_SCHEMA)
    payload, _ = capture_payload(provider)
    assert payload["think"] is True
    assert payload["format"] == WORKER_RESPONSE_SCHEMA
    assert payload["options"] == {"temperature": 0.0, "seed": 42, "top_k": 1, "num_ctx": 16384}


def test_reasoning_configuration_is_instance_local():
    retry = create_provider(think=True)
    initial = create_provider()
    assert capture_payload(retry)[0]["think"] is True
    assert capture_payload(initial)[0]["think"] is False
