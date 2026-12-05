
"""Shared Dart package identity resolution."""

import re
from pathlib import Path


class DartPackageError(ValueError):
    """Invalid or incompatible Dart package identity."""


_PACKAGE_NAME = re.compile(r"[a-z][a-z0-9_]*")

_PUBSPEC_NAME = re.compile(
    r"(?m)^name:[ \t]*([a-z][a-z0-9_]*)[ \t]*(?:#.*)?$"
)


def validate_package_name(name: str) -> str:
    if not isinstance(name, str) or not _PACKAGE_NAME.fullmatch(name):
        raise DartPackageError("Invalid Dart package name")

    return name


def resolve_package_name(
    graph_path: Path,
    explicit_name: str | None = None,
) -> str | None:
    """Resolve an explicit package or the project pubspec."""

    if explicit_name is not None:
        return validate_package_name(explicit_name)

    pubspec = graph_path.parent.parent / "pubspec.yaml"

    if not pubspec.is_file():
        return None

    match = _PUBSPEC_NAME.search(
        pubspec.read_text(encoding="utf-8-sig")
    )

    if not match:
        raise DartPackageError(
            "Cannot read Dart package name from pubspec.yaml"
        )

    return validate_package_name(match.group(1))


def validate_package_compatibility(
    current_name: str | None,
    previous_name: str | None,
) -> None:
    """Reject reuse across explicitly different Dart packages."""

    if current_name is not None:
        validate_package_name(current_name)

    if previous_name is not None:
        validate_package_name(previous_name)

    if previous_name is not None and current_name != previous_name:
        raise DartPackageError(
            "Dart package mismatch: "
            f"previous={previous_name!r}, "
            f"current={current_name!r}"
        )
