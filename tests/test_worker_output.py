import pytest

from cidd.contracts.sealed import (
    SealedContract,
    ContractDependency,
)
from cidd.providers.base import LLMResponse
from cidd.workers.isolated import WorkerResult
from cidd.workers.worker_response import StructuredWorkerResponse, SCHEMA
from cidd.engine.worker_output import (
    extract_worker_source,
    WorkerOutputError,
)


def make_contract():
    return SealedContract(
        "domain.Counter",
        "dart",
        "Implement Counter",
        (),
    )


def make_result(
    status="completed",
    dependencies=(),
    code="class Counter {}",
    issues=(),
    imports=(),
):
    structured = StructuredWorkerResponse(
        schema=SCHEMA,
        contract_id="domain.Counter",
        status=status,
        imports=imports,
        dependencies=dependencies,
        code=code,
        issues=issues,
        comments=(),
    )

    return WorkerResult(
        contract_id="domain.Counter",
        response=LLMResponse(content="structured JSON"),
        structured=structured,
    )


def test_extracts_valid_source():
    assert extract_worker_source(
        make_result(),
        make_contract(),
        require_structured=True,
    ) == "class Counter {}"


def test_rejects_unauthorized_dependency():
    result = make_result(
        dependencies=("infrastructure.Database",),
    )

    with pytest.raises(
        WorkerOutputError,
        match="Unauthorized dependencies",
    ):
        extract_worker_source(
            result,
            make_contract(),
            require_structured=True,
        )


def test_rejects_blocked_worker():
    result = make_result(
        status="blocked",
        code="",
        issues=("Missing required interface",),
    )

    with pytest.raises(
        WorkerOutputError,
        match="blocked",
    ):
        extract_worker_source(
            result,
            make_contract(),
            require_structured=True,
        )


def test_requires_structured_when_requested():
    result = WorkerResult(
        contract_id="domain.Counter",
        response=LLMResponse(content="class Counter {}"),
    )

    with pytest.raises(
        WorkerOutputError,
        match="Structured worker response required",
    ):
        extract_worker_source(
            result,
            make_contract(),
            require_structured=True,
        )


def test_preserves_legacy_mode():
    result = WorkerResult(
        contract_id="domain.Counter",
        response=LLMResponse(content="class Counter {}"),
    )

    assert extract_worker_source(
        result,
        make_contract(),
    ) == "class Counter {}"

def test_preserves_structured_imports():
    result = make_result(
        imports=("import 'dart:async';",),
    )

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    assert source == (
        "import 'dart:async';\n\n"
        "class Counter {}"
    )


def test_deduplicates_structured_imports():
    result = make_result(
        imports=(
            "import 'dart:async';",
            "import 'dart:async';",
        ),
    )

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    assert source.count("import 'dart:async';") == 1


def test_rejects_invalid_import_declaration():
    result = make_result(
        imports=("class Unexpected {}",),
    )

    with pytest.raises(
        WorkerOutputError,
        match="Invalid Dart import declaration",
    ):
        extract_worker_source(
            result,
            make_contract(),
            require_structured=True,
        )
