"""Stateless invocation. No tools, no repository, no arbitrary file access."""

from dataclasses import dataclass

from cidd.contracts.sealed import SealedContract
from cidd.providers.base import LLMProvider, LLMResponse
from cidd.workers.worker_response import (
    StructuredWorkerResponse,
    parse_worker_response,
)


@dataclass(frozen=True)
class WorkerResult:
    contract_id: str
    response: LLMResponse
    structured: StructuredWorkerResponse | None = None


class IsolatedWorker:
    def __init__(
        self,
        provider: LLMProvider,
        structured: bool = False,
        package_name: str | None = None,
    ) -> None:
        self._provider = provider
        self._structured = structured
        self._package_name = package_name

    def generate(self, contract: SealedContract) -> WorkerResult:
        if not isinstance(contract, SealedContract):
            raise TypeError("A SealedContract is required")

        system_prompt = """You are an expert code generator.

Implement exactly one software contract using the provided
specification, public interfaces, and implementation skill.

Rules:
- Follow the contract exactly.
- Preserve required public names, constructors, and signatures.
- Use only declared dependencies.
- Do not invent missing classes, methods, or imports.
- Implement all specified behavior.
- Do not invent import paths or package names.
- Use only explicitly provided import mappings.
- Do not generate imports for dependencies without a provided mapping.
"""

        if self._structured:
            system_prompt += """
OUTPUT PROTOCOL:
Return exactly one JSON object conforming to
cidd.worker-response/0.2.

Required fields:
schema, contract_id, status, imports,
dependencies, code, issues, comments.

Rules:
- Set schema to "cidd.worker-response/0.2".
- contract_id must equal the requested contract.
- Use status "completed" only when implementation succeeds.
- Return the complete implementation in "code".
- Encode source-code line breaks correctly in JSON.
- Do not double-escape source-code line breaks.
- After JSON decoding, the code must contain actual
  line breaks between statements.
- Never emit literal backslash-n sequences outside
  valid source-code strings or comments.
- Declare required imports in the "imports" array.
- For Dart, each imports entry must be a complete import statement.
- Do not duplicate import statements inside "code".
- Use status "blocked" when required information is missing.
- For blocked or failed status, return empty code and explain issues.
- For completed status, return no unresolved issues.
- Do not invent dependencies or imports.
- Do not include Markdown or explanations outside JSON.
"""
        else:
            system_prompt += """
Return only valid source code, without Markdown or explanations.
"""

        # Build isolated contract context.
        parts = [
            f"CONTRACT ID: {contract.contract_id}",
            f"LANGUAGE: {contract.language}",
            f"SPECIFICATION:\n{contract.specification}",
        ]

        if contract.skill:
            parts.append(
                f"GENERATION SKILL:\n{contract.skill}"
            )

        parts.append("DEPENDENCY INTERFACES:")

        if contract.dependencies:
            parts.extend(
                f"[{dependency.contract_id}]\n{dependency.interface}"
                for dependency in contract.dependencies
            )
        else:
            parts.append("None")

        # Derive canonical imports from direct dependencies.
        # Never expose the complete project graph to the worker.
        if (
            contract.language.lower() == "dart"
            and self._package_name is not None
        ):
            from cidd.engine.sanitizer import _path

            parts.append(
                "DART PACKAGE NAME: "
                + self._package_name
            )

            parts.append("DART IMPORT MAPPINGS:")

            if contract.dependencies:
                for dependency in contract.dependencies:
                    uri = _path(
                        dependency.contract_id,
                        self._package_name,
                    )

                    parts.append(
                        f"[{dependency.contract_id}]\n"
                        f"import '{uri}';"
                    )
            else:
                parts.append("None")

        # Invoke the provider.
        response = self._provider.generate(
            system_prompt,
            "\n\n".join(parts),
        )

        structured_response = None

        if self._structured:
            structured_response = parse_worker_response(
                response.content,
                expected_contract_id=contract.contract_id,
            )

        return WorkerResult(
            contract_id=contract.contract_id,
            response=response,
            structured=structured_response,
        )
