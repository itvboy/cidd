import pytest

from cidd.engine.retry_policy import AttemptSettings, FailureKind, RetryPolicy


def test_default_first_attempt():
    assert RetryPolicy().first_attempt() == AttemptSettings(1, False, False)


def test_validation_failure_enables_reasoning_and_feedback():
    assert RetryPolicy().after_failure(1, FailureKind.VALIDATION) == AttemptSettings(2, True, True)


def test_default_retry_budget_exhausted():
    assert RetryPolicy().after_failure(2, FailureKind.VALIDATION) is None


def test_single_attempt_disables_retry():
    assert RetryPolicy(max_attempts=1).after_failure(1, FailureKind.VALIDATION) is None


@pytest.mark.parametrize('failure', [FailureKind.PROVIDER, FailureKind.INTERNAL])
def test_non_validation_failures_do_not_retry(failure):
    assert RetryPolicy().after_failure(1, failure) is None


def test_custom_settings():
    policy = RetryPolicy(max_attempts=3, initial_think=True, retry_think=False)
    assert policy.first_attempt() == AttemptSettings(1, True, False)
    assert policy.after_failure(2, FailureKind.VALIDATION) == AttemptSettings(3, False, True)
    assert policy.after_failure(3, FailureKind.VALIDATION) is None


@pytest.mark.parametrize('value', [0, -1, True, 1.5])
def test_invalid_budget(value):
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=value)


@pytest.mark.parametrize('value', [0, 3, True])
def test_invalid_attempt_number(value):
    with pytest.raises(ValueError):
        RetryPolicy().after_failure(value, FailureKind.VALIDATION)


def test_invalid_thinking_configuration():
    with pytest.raises(ValueError):
        RetryPolicy(retry_think='true')
