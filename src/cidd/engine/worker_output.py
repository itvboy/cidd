"""Extract source from validated isolated worker responses."""

from cidd.contracts.sealed import SealedContract
from cidd.workers.isolated import WorkerResult

import re


class WorkerOutputError(ValueError):
    """Worker output violates the sealed contract."""


def extract_worker_source(
    result: WorkerResult,
    contract: SealedContract,
    *,
    require_structured: bool = False,
) -> str:

    if result.contract_id != contract.contract_id:
        raise WorkerOutputError("Worker result contract mismatch")

    structured = result.structured

    if structured is None:
        if require_structured:
            raise WorkerOutputError(
                "Structured worker response required"
            )
        return result.response.content

    if structured.contract_id != contract.contract_id:
        raise WorkerOutputError(
            "Structured response contract mismatch"
        )

    if structured.status != "completed":
        raise WorkerOutputError(
            f"Worker {contract.contract_id} reported "
            f"{structured.status}: {', '.join(structured.issues)}"
        )

    allowed_dependencies = {
        dependency.contract_id
        for dependency in contract.dependencies
    }

    declared_dependencies = set(structured.dependencies)

    unauthorized = declared_dependencies - allowed_dependencies

    if unauthorized:
        raise WorkerOutputError(
            "Unauthorized dependencies: "
            + ", ".join(sorted(unauthorized))
        )

    if contract.language != "dart" or not structured.imports:
        return structured.code

    imports = []

    for declaration in structured.imports:
        statement = declaration.strip()

        # Normalize unambiguous bare Dart import URIs.
        # Import authorization remains the sanitizer's responsibility.
        if re.fullmatch(
            r"(?:dart:[a-z][a-z0-9_]*|"
            r"package:[a-z][a-z0-9_]*/"
            r"(?:[A-Za-z0-9_]+/)*"
            r"[A-Za-z0-9_]+\.dart);?",
            statement,
        ):
            uri = statement.removesuffix(";")
            statement = f"import '{uri}';"
        if not re.fullmatch(
            r"""import\s+(['"])[^'"\r\n]+\1"""
            r"""(?:[ \t]+as[ \t]+[A-Za-z_]\w*)?[ \t]*;""",
            statement,
        ):
            raise WorkerOutputError(
                f"Invalid Dart import declaration: {statement}"
            )

        if statement not in imports:
            imports.append(statement)

    return "\n".join(imports) + "\n\n" + structured.code
