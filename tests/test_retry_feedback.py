from cidd.engine.retry import FeedbackProvider
from cidd.providers.base import LLMResponse

class Dummy:
    def __init__(self):
        self.system = None
        self.user = None
    def generate(self, system_prompt, user_prompt):
        self.system, self.user = system_prompt, user_prompt
        return LLMResponse(content='class TodoView {}', input_tokens=4, output_tokens=5)

def test_retry_feedback_is_scoped_to_user_message():
    original = Dummy()
    response = FeedbackProvider(original, 'argument_type_not_assignable at line 149').generate('system unchanged', 'CONTRACT ID: presentation.TodoView')
    assert original.system == 'system unchanged'
    assert original.user.startswith('CONTRACT ID: presentation.TodoView')
    assert 'argument_type_not_assignable at line 149' in original.user
    assert 'Do not patch previous code' in original.user
    assert response.input_tokens == 4


import json

from cidd.contracts.sealed import SealedContract
from cidd.workers.isolated import IsolatedWorker
from cidd.workers.worker_response import SCHEMA
from cidd.engine.worker_output import extract_worker_source


class StructuredDummy:
    def __init__(self):
        self.calls = []

    def generate(self, system_prompt, user_prompt):
        self.calls.append(
            (system_prompt, user_prompt)
        )

        return LLMResponse(
            content=json.dumps({
                "schema": SCHEMA,
                "contract_id": "presentation.TodoView",
                "status": "completed",
                "imports": [
                    "package:flutter/material.dart",
                ],
                "dependencies": [],
                "code": "class TodoView {}",
                "issues": [],
                "comments": [],
            }),
            input_tokens=100,
            output_tokens=50,
        )


def test_structured_feedback_worker():
    provider = StructuredDummy()

    feedback = (
        "undefined_named_parameter: "
        "The named parameter 'backgroundColor' "
        "isn't defined."
    )

    contract = SealedContract(
        "presentation.TodoView",
        "dart",
        "Implement TodoView",
        (),
    )

    worker = IsolatedWorker(
        FeedbackProvider(provider, feedback),
        structured=True,
        package_name="taxicat_mobile",
    )

    result = worker.generate(contract)

    source = extract_worker_source(
        result,
        contract,
        require_structured=True,
    )

    assert len(provider.calls) == 1

    system_prompt, user_prompt = provider.calls[0]

    assert user_prompt.startswith(
        "CONTRACT ID: presentation.TodoView"
    )

    assert "DART PACKAGE NAME: taxicat_mobile" in user_prompt
    assert "DART IMPORT MAPPINGS:" in user_prompt

    assert (
        "VALIDATION FEEDBACK (FOR THIS CONTRACT ONLY):"
        in user_prompt
    )

    assert feedback in user_prompt
    assert feedback not in system_prompt

    assert result.structured is not None

    assert source == (
        "import 'package:flutter/material.dart';\n\n"
        "class TodoView {}"
    )

    assert result.response.input_tokens == 100
    assert result.response.output_tokens == 50


import pytest

from cidd.engine.generation import PromptRecordingProvider
from cidd.workers.worker_response import WorkerResponseError


class InvalidJsonProvider:
    def __init__(self):
        self.calls = 0

    def generate(self, system_prompt, user_prompt):
        self.calls += 1

        return LLMResponse(
            content='{"schema": "cidd.worker-response/0.2",',
            input_tokens=4772,
            output_tokens=4845,
        )


def test_preserves_failed_structured_inference(tmp_path):
    provider = InvalidJsonProvider()

    recorder = PromptRecordingProvider(
        FeedbackProvider(
            provider,
            "Correct undefined_named_parameter",
        )
    )

    recorder.response_path = (
        tmp_path
        / "responses"
        / "presentation.TodoView.raw.txt"
    )

    contract = SealedContract(
        "presentation.TodoView",
        "dart",
        "Implement TodoView",
        (),
    )

    worker = IsolatedWorker(
        recorder,
        structured=True,
        package_name="taxicat_mobile",
    )

    with pytest.raises(
        WorkerResponseError,
        match="invalid JSON",
    ):
        worker.generate(contract)

    # The failed inference must remain observable.
    assert provider.calls == 1
    assert recorder.response is not None

    assert recorder.response.input_tokens == 4772
    assert recorder.response.output_tokens == 4845

    assert recorder.response_path.is_file()

    assert recorder.response_path.read_bytes() == (
        b'{"schema": "cidd.worker-response/0.2",'
    )
