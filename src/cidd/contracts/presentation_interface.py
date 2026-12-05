
"""Deterministic public interfaces for Flutter presentation contracts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from cidd.genome.parser import GenomeError


@dataclass(frozen=True)
class ConstructorParameter:
    dependency_id: str
    type_name: str
    parameter_name: str


@dataclass(frozen=True)
class PresentationInterface:
    class_name: str
    parameters: tuple[ConstructorParameter, ...]

    def declaration(self) -> str:
        """Render the public API supplied to the isolated worker."""

        lines = [
            f"// CIDD SEALED PUBLIC API: {self.class_name}",
            "// API declaration only; not a complete implementation.",
            "// Implement as a StatelessWidget or StatefulWidget.",
            "// Preserve the constructor and injected dependencies.",
            f"class {self.class_name} {{",
        ]

        for parameter in self.parameters:
            lines.append(
                f"  final {parameter.type_name} "
                f"{parameter.parameter_name};"
            )

        if self.parameters:
            lines.append("")

        lines.extend([
            f"  const {self.class_name}({{",
            "    super.key,",
        ])

        for parameter in self.parameters:
            lines.append(
                f"    required this.{parameter.parameter_name},"
            )

        lines.extend([
            "  });",
            "}",
        ])

        return "\n".join(lines)

    def invocation(
        self,
        repository_variable: str = "repository",
    ) -> str:
        """Render constructor invocation for the composition root."""

        arguments = [
            f"{parameter.parameter_name}: "
            f"{parameter.type_name}({repository_variable})"
            for parameter in self.parameters
        ]

        return (
            f"{self.class_name}("
            + ", ".join(arguments)
            + ")"
        )


def derive_presentation_interface(
    contract_id: str,
    dependency_ids: Iterable[str],
) -> PresentationInterface:
    """Derive a Flutter screen API from declared dependencies."""

    prefix = "presentation."

    if not contract_id.startswith(prefix):
        raise GenomeError(
            f"Expected presentation contract: {contract_id}"
        )

    class_name = contract_id[len(prefix):]

    if not re.fullmatch(r"[A-Z][A-Za-z0-9_]*", class_name):
        raise GenomeError(
            f"Invalid Dart screen class name: {class_name}"
        )

    parameters = []
    seen_dependencies = set()
    seen_names = {"key"}

    for dependency_id in dependency_ids:
        if dependency_id in seen_dependencies:
            raise GenomeError(
                f"{contract_id}: duplicate dependency "
                f"{dependency_id}"
            )

        seen_dependencies.add(dependency_id)

        # Domain dependencies provide public type information,
        # not constructor-injected application services.
        if not dependency_id.startswith("application."):
            continue

        type_name = dependency_id.split(".", 1)[1]

        if not re.fullmatch(r"[A-Z][A-Za-z0-9_]*", type_name):
            raise GenomeError(
                f"{contract_id}: invalid use-case type {type_name}"
            )

        # Preserve the existing bootstrap naming convention.
        parameter_name = type_name[0].lower() + type_name[1:]

        if parameter_name in seen_names:
            raise GenomeError(
                f"{contract_id}: duplicate or reserved constructor "
                f"parameter {parameter_name}"
            )

        seen_names.add(parameter_name)

        parameters.append(
            ConstructorParameter(
                dependency_id=dependency_id,
                type_name=type_name,
                parameter_name=parameter_name,
            )
        )

    return PresentationInterface(
        class_name=class_name,
        parameters=tuple(parameters),
    )
