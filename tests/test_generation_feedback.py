import pytest

from cidd.engine.generation_feedback import (
    FeedbackCode, SourceFormatError, build_generation_feedback,
)
from cidd.engine.sanitizer import SanitizationError
from cidd.engine.worker_output import WorkerOutputError
from cidd.workers.worker_response import WorkerResponseError
from cidd.providers.base import LLMProviderError, LLMResponse
from cidd.engine.retry import FeedbackProvider
from cidd.workers.isolated import IsolatedWorker
from cidd.contracts.sealed import SealedContract


@pytest.mark.parametrize('error,code', [
    (WorkerResponseError('Invalid response fields: SECRET_SOURCE'), FeedbackCode.RESPONSE_PROTOCOL),
    (WorkerOutputError('Worker failed: SECRET_SOURCE'), FeedbackCode.CONTRACT_OUTPUT),
    (WorkerOutputError('Unauthorized dependencies: SECRET_SOURCE'), FeedbackCode.CONTRACT_OUTPUT),
    (WorkerOutputError('Invalid Dart import declaration: SECRET_SOURCE'), FeedbackCode.IMPORT_POLICY),
    (SanitizationError('Unknown or undeclared import: SECRET_SOURCE'), FeedbackCode.IMPORT_POLICY),
    (SanitizationError('Self-import alias is referenced: SECRET_SOURCE'), FeedbackCode.IMPORT_POLICY),
    (SanitizationError('Worker redefined dependency contracts: SECRET_SOURCE'), FeedbackCode.DEPENDENCY_OWNERSHIP),
    (SanitizationError('Empty source'), FeedbackCode.SOURCE_FORMAT),
    (SanitizationError('Ambiguous Markdown or multiple code fences'), FeedbackCode.SOURCE_FORMAT),
    (SourceFormatError('SECRET_SOURCE'), FeedbackCode.SOURCE_FORMAT),
])
def test_controlled_feedback(error, code):
    feedback = build_generation_feedback(error)
    assert feedback.code == code
    assert feedback.message
    assert 'SECRET_SOURCE' not in feedback.message


@pytest.mark.parametrize('error', [
    LLMProviderError('offline'), RuntimeError('internal error'),
    ValueError('unknown error'), SanitizationError('Invalid Dart package name'),
    SanitizationError('Current contract missing from graph'),
    SanitizationError('Dependency missing from graph'),
    WorkerOutputError('Worker result contract mismatch'),
    SanitizationError('unknown sanitizer failure'),
])
def test_nonretryable_errors(error):
    assert build_generation_feedback(error) is None


def test_feedback_worker_preserves_contract_and_excludes_previous_source():
    class Recorder:
        def generate(self, system_prompt, user_prompt):
            self.messages = system_prompt, user_prompt
            return LLMResponse('class Example {}')

    contract = SealedContract('domain.Example', 'dart', 'Implement Example')
    baseline = Recorder()
    IsolatedWorker(baseline).generate(contract)
    retry = Recorder()
    feedback = build_generation_feedback(WorkerOutputError('Worker failed: SECRET_SOURCE'))
    IsolatedWorker(FeedbackProvider(retry, feedback.message)).generate(contract)
    assert retry.messages[0] == baseline.messages[0]
    assert retry.messages[1].startswith(baseline.messages[1])
    assert feedback.message in retry.messages[1]
    assert 'SECRET_SOURCE' not in retry.messages[1]
    assert contract.specification == 'Implement Example'
