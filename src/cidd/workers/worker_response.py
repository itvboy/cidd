"""Validated structured responses from isolated LLM workers."""

from dataclasses import dataclass
import json


SCHEMA = "cidd.worker-response/0.2"

FIELDS = {
    "schema",
    "contract_id",
    "status",
    "imports",
    "dependencies",
    "code",
    "issues",
    "comments",
}

STATUSES = {"completed", "blocked", "failed"}

TRAILING_MARKERS = ("<|eot|>",)


def normalize_worker_content(content: str) -> str:
    """Remove recognized model termination markers only."""

    normalized = content.strip()

    for marker in TRAILING_MARKERS:
        if normalized.endswith(marker):
            normalized = normalized[:-len(marker)].rstrip()

    return normalized


class WorkerResponseError(ValueError):
    """Invalid or inconsistent worker response."""


@dataclass(frozen=True)
class StructuredWorkerResponse:
    schema: str
    contract_id: str
    status: str
    imports: tuple[str, ...]
    dependencies: tuple[str, ...]
    code: str
    issues: tuple[str, ...]
    comments: tuple[str, ...]


def parse_worker_response(
    content: str,
    expected_contract_id: str,
) -> StructuredWorkerResponse:

    try:
        data = json.loads(normalize_worker_content(content))
    except (ValueError, TypeError) as exc:
        raise WorkerResponseError(
            "Worker returned invalid JSON"
        ) from exc

    if not isinstance(data, dict):
        raise WorkerResponseError(
            "Worker response must be a JSON object"
        )

    if set(data) != FIELDS:
        missing = FIELDS - set(data)
        extra = set(data) - FIELDS
        raise WorkerResponseError(
            f"Invalid response fields: missing={sorted(missing)}, "
            f"extra={sorted(extra)}"
        )

    if data["schema"] != SCHEMA:
        raise WorkerResponseError("Unsupported worker schema")

    if (
        not isinstance(data["contract_id"], str)
        or data["contract_id"] != expected_contract_id
    ):
        raise WorkerResponseError("Contract ID mismatch")

    if (
        not isinstance(data["status"], str)
        or data["status"] not in STATUSES
    ):
        raise WorkerResponseError("Invalid worker status")

    if not isinstance(data["code"], str):
        raise WorkerResponseError("Code must be a string")

    for field in ("imports", "dependencies", "issues", "comments"):
        value = data[field]
        if not isinstance(value, list) or not all(
            isinstance(item, str) for item in value
        ):
            raise WorkerResponseError(
                f"{field} must be a list of strings"
            )

    if data["status"] == "completed":
        if not data["code"].strip():
            raise WorkerResponseError(
                "Completed response has no code"
            )
        if data["issues"]:
            raise WorkerResponseError(
                "Completed response reports unresolved issues"
            )
    else:
        if data["code"].strip():
            raise WorkerResponseError(
                "Blocked or failed response must not contain code"
            )
        if not data["issues"]:
            raise WorkerResponseError(
                "Blocked or failed response must explain why"
            )

    return StructuredWorkerResponse(
        schema=data["schema"],
        contract_id=data["contract_id"],
        status=data["status"],
        imports=tuple(data["imports"]),
        dependencies=tuple(data["dependencies"]),
        code=data["code"],
        issues=tuple(data["issues"]),
        comments=tuple(data["comments"]),
    )
