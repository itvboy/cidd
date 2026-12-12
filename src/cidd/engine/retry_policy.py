"""Provider-neutral, bounded generation retry decisions."""
from dataclasses import dataclass
from enum import Enum


class FailureKind(str, Enum):
    VALIDATION = "validation"
    PROVIDER = "provider"
    INTERNAL = "internal"


@dataclass(frozen=True)
class AttemptSettings:
    number: int
    think: bool
    include_feedback: bool


@dataclass(frozen=True)
class RetryPolicy:
    """Return settings for the next attempt; never execute inference."""

    max_attempts: int = 2
    initial_think: bool = False
    retry_think: bool = True

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if type(self.initial_think) is not bool or type(self.retry_think) is not bool:
            raise ValueError("thinking settings must be booleans")

    def first_attempt(self) -> AttemptSettings:
        return AttemptSettings(1, self.initial_think, False)

    def after_failure(
        self, attempt_number: int, failure: FailureKind
    ) -> AttemptSettings | None:
        if type(attempt_number) is not int or not 1 <= attempt_number <= self.max_attempts:
            raise ValueError("attempt_number is outside the configured bounds")
        if attempt_number >= self.max_attempts or failure != FailureKind.VALIDATION:
            return None
        return AttemptSettings(attempt_number + 1, self.retry_think, True)
