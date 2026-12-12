"""Controlled feedback for rejected generation attempts; no model text is reused."""
from dataclasses import dataclass
from enum import Enum

from cidd.engine.sanitizer import SanitizationError
from cidd.engine.worker_output import WorkerOutputError
from cidd.workers.worker_response import WorkerResponseError


class FeedbackCode(str, Enum):
    RESPONSE_PROTOCOL = "response_protocol"
    CONTRACT_OUTPUT = "contract_output"
    SOURCE_FORMAT = "source_format"
    IMPORT_POLICY = "import_policy"
    DEPENDENCY_OWNERSHIP = "dependency_ownership"


_MESSAGES = {
    FeedbackCode.RESPONSE_PROTOCOL: "Return exactly one valid structured response matching the required schema, contract ID, field types and status rules.",
    FeedbackCode.CONTRACT_OUTPUT: "Complete the requested contract using only its declared dependencies. Follow the output protocol and report no unresolved issues when completed.",
    FeedbackCode.SOURCE_FORMAT: "Return complete, nonempty source code without Markdown fences or surrounding explanations.",
    FeedbackCode.IMPORT_POLICY: "Use only authorized imports and the supplied canonical import mappings. Do not invent paths or reference a self-import alias.",
    FeedbackCode.DEPENDENCY_OWNERSHIP: "Implement only this contract. Do not redefine any dependency contracts.",
}


class SourceFormatError(ValueError):
    """Generated source was empty or contained disallowed fences."""


@dataclass(frozen=True)
class GenerationFeedback:
    code: FeedbackCode

    @property
    def message(self) -> str:
        return _MESSAGES[self.code]


def build_generation_feedback(error: Exception) -> GenerationFeedback | None:
    """Classify known validation errors, never forwarding exception text.

    Unknown errors and invalid engine configuration are not retryable here.
    """
    if isinstance(error, WorkerResponseError):
        return GenerationFeedback(FeedbackCode.RESPONSE_PROTOCOL)
    if isinstance(error, WorkerOutputError):
        if str(error) == "Worker result contract mismatch":
            return None
        if str(error).startswith("Invalid Dart import declaration:"):
            return GenerationFeedback(FeedbackCode.IMPORT_POLICY)
        return GenerationFeedback(FeedbackCode.CONTRACT_OUTPUT)
    if isinstance(error, SourceFormatError):
        return GenerationFeedback(FeedbackCode.SOURCE_FORMAT)
    if isinstance(error, SanitizationError):
        message = str(error)
        if message in {"Empty source", "Ambiguous Markdown or multiple code fences"}:
            return GenerationFeedback(FeedbackCode.SOURCE_FORMAT)
        if message.startswith(("Unknown or undeclared import:", "Self-import alias is referenced:")):
            return GenerationFeedback(FeedbackCode.IMPORT_POLICY)
        if message.startswith("Worker redefined dependency contracts:"):
            return GenerationFeedback(FeedbackCode.DEPENDENCY_OWNERSHIP)
    return None
