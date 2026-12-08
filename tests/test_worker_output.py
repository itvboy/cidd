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


@pytest.mark.parametrize(
    "uri",
    (
        "dart:async",
        "dart:convert",
        "dart:io",
        "package:flutter/material.dart",
        "package:mapbox_maps_flutter/mapbox_maps_flutter.dart",
        "package:business_app/domain/product.dart",
        "dart:async;",
        "dart:convert;",
        "dart:io;",
        "package:flutter/material.dart;",
        "package:mapbox_maps_flutter/mapbox_maps_flutter.dart;",
        "package:business_app/domain/product.dart;",
    ),
)
def test_normalizes_bare_dart_import_uri(uri):
    result = make_result(imports=(uri,))

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    assert source == (
        f"import '{uri.removesuffix(';')}';\n\n"
        "class Counter {}"
    )

def test_deduplicates_bare_and_complete_imports():
    result = make_result(
        imports=(
            "dart:async",
            "import 'dart:async';",
            "dart:async",
        ),
    )

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    assert source.count("import 'dart:async';") == 1


def test_normalizes_mixed_import_formats():
    result = make_result(
        imports=(
            "import 'dart:async';",
            "dart:convert",
            "import 'package:flutter/material.dart';",
            "package:mapbox_maps_flutter/mapbox_maps_flutter.dart",
        ),
    )

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    assert source == (
        "import 'dart:async';\n"
        "import 'dart:convert';\n"
        "import 'package:flutter/material.dart';\n"
        "import 'package:mapbox_maps_flutter/mapbox_maps_flutter.dart';"
        "\n\n"
        "class Counter {}"
    )


@pytest.mark.parametrize(
    "invalid_uri",
    (
        "../../domain/ride.dart",
        "domain/ride.dart",
        "package:",
        "dart:",
        "package:unknown",
        "dart:async; class Unexpected {}",
        "package:flutter/material.dart\nclass Unexpected {}",
        "package:app/../domain/ride.dart",
        "https://example.com/code.dart",
        "dart:async;;",
        "package:flutter/material.dart;;",
        "package:flutter/material.dart; class Unexpected {}",
    ),
)
def test_rejects_ambiguous_or_malformed_import_uri(
    invalid_uri,
):
    result = make_result(
        imports=(invalid_uri,),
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


@pytest.mark.parametrize(
    "uri",
    (
        "package:unknown_package/external.dart",
        "package:business_app/domain/customer.dart",
        "package:business_app/infrastructure/database.dart",
        "package:unknown_package/external.dart;",
        "package:business_app/domain/customer.dart;",
        "package:business_app/infrastructure/database.dart;",
    ),
)

def test_normalized_import_does_not_bypass_authorization(uri):
    from cidd.engine.sanitizer import (
        sanitize_dart,
        SanitizationError,
    )

    result = make_result(imports=(uri,))

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    # Syntactic normalization must succeed.
    assert f"import '{uri.removesuffix(';')}';" in source

    # Architectural authorization must still fail.
    with pytest.raises(
        SanitizationError,
        match="Unknown or undeclared import",
    ):
        sanitize_dart(
            source,
            contract_id="domain.Counter",
            dependencies=(),
            all_contract_ids=(
                "domain.Counter",
                "domain.Customer",
                "infrastructure.Database",
            ),
            package_name="business_app",
        )


def test_normalized_authorized_external_import():
    from cidd.engine.sanitizer import sanitize_dart

    uri = (
        "package:mapbox_maps_flutter/"
        "mapbox_maps_flutter.dart"
    )

    result = make_result(imports=(uri,))

    source = extract_worker_source(
        result,
        make_contract(),
        require_structured=True,
    )

    sanitized = sanitize_dart(
        source,
        contract_id="domain.Counter",
        dependencies=(),
        all_contract_ids=("domain.Counter",),
        package_name="business_app",
        allowed_external=(uri,),
    )

    assert f"import '{uri}';" in sanitized.source
    assert sanitized.imports_rewritten == 0
