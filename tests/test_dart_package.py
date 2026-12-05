
"""Tests for shared Dart package identity resolution."""

import pytest

from cidd.engine.dart_package import (
    DartPackageError,
    resolve_package_name,
    validate_package_name,
    validate_package_compatibility,
)


def test_valid_package_name():
    assert validate_package_name(
        "taxicat_mobile"
    ) == "taxicat_mobile"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "TaxiCat",
        "taxicat-mobile",
        "123taxicat",
        "taxicat mobile",
        "../taxicat",
    ],
)
def test_invalid_package_name(name):
    with pytest.raises(
        DartPackageError,
        match="Invalid Dart package name",
    ):
        validate_package_name(name)


def test_explicit_package_without_pubspec(tmp_path):
    graph = tmp_path / "runs" / "graph.json"

    assert resolve_package_name(
        graph,
        "taxicat_mobile",
    ) == "taxicat_mobile"


def test_resolve_package_from_pubspec(tmp_path):
    graph = tmp_path / "runs" / "graph.json"

    (tmp_path / "pubspec.yaml").write_text(
        "name: taxicat_mobile\n",
        encoding="utf-8",
    )

    assert resolve_package_name(graph) == "taxicat_mobile"


def test_pubspec_with_inline_comment(tmp_path):
    graph = tmp_path / "runs" / "graph.json"

    (tmp_path / "pubspec.yaml").write_text(
        "name: taxicat_mobile # Application package\n",
        encoding="utf-8",
    )

    assert resolve_package_name(graph) == "taxicat_mobile"


def test_explicit_package_has_priority(tmp_path):
    graph = tmp_path / "runs" / "graph.json"

    (tmp_path / "pubspec.yaml").write_text(
        "name: old_package\n",
        encoding="utf-8",
    )

    assert resolve_package_name(
        graph,
        "taxicat_mobile",
    ) == "taxicat_mobile"


def test_missing_pubspec(tmp_path):
    graph = tmp_path / "runs" / "graph.json"

    assert resolve_package_name(graph) is None


def test_invalid_pubspec(tmp_path):
    graph = tmp_path / "runs" / "graph.json"

    (tmp_path / "pubspec.yaml").write_text(
        "version: 1.0.0\n",
        encoding="utf-8",
    )

    with pytest.raises(
        DartPackageError,
        match="Cannot read Dart package name",
    ):
        resolve_package_name(graph)


def test_same_package_is_compatible():
    validate_package_compatibility(
        "taxicat_mobile",
        "taxicat_mobile",
    )


def test_different_package_is_rejected():
    with pytest.raises(
        DartPackageError,
        match="Dart package mismatch",
    ):
        validate_package_compatibility(
            "radar_botanero",
            "taxicat_mobile",
        )


def test_legacy_manifest_is_accepted():
    validate_package_compatibility(
        "taxicat_mobile",
        None,
    )


def test_missing_current_package_is_rejected():
    with pytest.raises(
        DartPackageError,
        match="Dart package mismatch",
    ):
        validate_package_compatibility(
            None,
            "taxicat_mobile",
        )


def test_packages_not_required():
    validate_package_compatibility(None, None)
