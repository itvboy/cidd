import json
import pytest

from cidd.workers.worker_response import (
    parse_worker_response,
    WorkerResponseError,
    SCHEMA,
)


def valid_response():
    return {
        "schema": SCHEMA,
        "contract_id": "domain.Todo",
        "status": "completed",
        "imports": [],
        "dependencies": [],
        "code": "class Todo {}",
        "issues": [],
        "comments": [],
    }


def test_valid_completed_response():
    result = parse_worker_response(
        json.dumps(valid_response()),
        "domain.Todo",
    )

    assert result.status == "completed"
    assert result.code == "class Todo {}"


def test_rejects_invalid_json():
    with pytest.raises(WorkerResponseError):
        parse_worker_response(
            "class Todo {}",
            "domain.Todo",
        )


def test_rejects_contract_mismatch():
    with pytest.raises(WorkerResponseError, match="Contract ID"):
        parse_worker_response(
            json.dumps(valid_response()),
            "domain.Ride",
        )


def test_rejects_empty_completed_code():
    response = valid_response()
    response["code"] = ""

    with pytest.raises(WorkerResponseError, match="no code"):
        parse_worker_response(
            json.dumps(response),
            "domain.Todo",
        )


def test_accepts_blocked_response():
    response = valid_response()
    response["status"] = "blocked"
    response["code"] = ""
    response["issues"] = ["Missing required interface"]

    result = parse_worker_response(
        json.dumps(response),
        "domain.Todo",
    )

    assert result.status == "blocked"
    assert result.issues == ("Missing required interface",)


def test_rejects_missing_fields():
    response = valid_response()
    del response["dependencies"]

    with pytest.raises(WorkerResponseError, match="missing"):
        parse_worker_response(
            json.dumps(response),
            "domain.Todo",
        )
