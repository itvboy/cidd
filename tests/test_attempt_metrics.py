from cidd.engine.attempt_metrics import summarize_attempts, failure_kind
from cidd.providers.base import LLMProviderError


def attempt(status, tokens=10):
    return dict(status=status, input_tokens=tokens, output_tokens=5, elapsed_seconds=0.5)


def test_recovery_summary():
    report = summarize_attempts([
        dict(status='GENERATED', attempts=[attempt('FAILED'), attempt('GENERATED')]),
        dict(status='GENERATED', attempts=[attempt('GENERATED')]),
        dict(status='FAILED', attempts=[attempt('FAILED'), attempt('FAILED')]),
        dict(status='REUSED'),
    ])
    assert report['attempt_count'] == 5
    assert report['recorded_contracts'] == 3
    assert report['first_attempt_successes'] == 1
    assert report['retried_contracts'] == 2
    assert report['recovered_contracts'] == 1
    assert report['unrecovered_retried_contracts'] == 1
    assert report['input_tokens'] == 50
    assert report['elapsed_seconds'] == 2.5


def test_missing_tokens_are_not_claimed_complete():
    report = summarize_attempts([dict(status='FAILED', attempts=[attempt('FAILED', None)])])
    assert report['input_tokens'] == 0
    assert report['input_tokens_complete'] is False
    assert report['output_tokens_complete'] is True


def test_no_recorded_attempts():
    assert summarize_attempts([dict(status='REUSED')])['attempt_count'] == 0


def test_failure_kind():
    assert failure_kind(None, None) is None
    assert failure_kind(ValueError(), object()) == 'validation'
    assert failure_kind(LLMProviderError(), None) == 'provider'
    assert failure_kind(RuntimeError(), None) == 'internal'
