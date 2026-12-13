"""Graph-verified generation into a staging area. Never alters application sources."""
from __future__ import annotations
from cidd.engine.progress import contract_progress
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import re
import time
from datetime import datetime

from cidd.contracts.sealed import ContractDependency, SealedContract
from cidd.workers.isolated import IsolatedWorker
from cidd.providers.base import LLMProvider
from cidd.engine.retry_policy import RetryPolicy, FailureKind
from cidd.engine.attempt_metrics import failure_kind, summarize_attempts
from cidd.engine.fidelity import validate_fidelity
from cidd.engine.generation_feedback import build_generation_feedback, SourceFormatError
from typing import Callable
from cidd.engine.retry_policy import AttemptSettings
from cidd.engine.integrations import allowed_external_imports
from cidd.engine.worker_output import extract_worker_source
from cidd.engine.dart_package import (
    DartPackageError,
    resolve_package_name,
)


# Local debugging; never affects the model's input or generated source.
INCLUDE_DEBUG_CONTEXT = True


class PromptRecordingProvider(LLMProvider):
    """Capture prompts and persist original provider responses."""

    def __init__(self, delegate: LLMProvider):
        self.delegate = delegate
        self.messages: tuple[str, str] | None = None
        self.response_path: Path | None = None
        self.response = None
        self.feedback: str | None = None

    def generate(self, system_prompt: str, user_prompt: str):
        if self.feedback is not None:
            user_prompt += "\n\nVALIDATION FEEDBACK:\n" + self.feedback
        self.messages = (system_prompt, user_prompt)
        self.response = None

        response = self.delegate.generate(
            system_prompt,
            user_prompt,
        )

        self.response = response

        if self.response_path is not None:
            self.response_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            self.response_path.write_bytes(
                response.content.encode("utf-8")
            )

        return response

def debug_source(source: str, messages: tuple[str, str], language: str) -> str:
    """Append the original LLM messages as language-specific comments."""
    prefix = "#" if language.lower() == "python" else "//"
    system_prompt, user_prompt = messages
    lines = [source.rstrip("\n"), "", f"{prefix} ------- PROMPT USED -------"]
    lines.extend(f"{prefix} {line}" for line in system_prompt.split("\n"))
    lines.append(f"{prefix} ------- CONTEXT USED -------")
    lines.extend(f"{prefix} {line}" for line in user_prompt.split("\n"))
    lines.append(f"{prefix} ------- END CIDD DEBUG CONTEXT -------")
    return "\n".join(lines) + "\n"


class GenerationError(ValueError):
    pass


def load_verified_graph(path: Path) -> tuple[SealedContract, ...]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "cidd.contract-graph/0.1":
        raise GenerationError("Unsupported contract graph schema")
    contracts = []
    ids = set()
    for item in data.get("contracts", []):
        if not isinstance(item, dict):
            raise GenerationError("Malformed contract")
        cid = item["id"]
        if cid in ids:
            raise GenerationError(f"Duplicate contract: {cid}")
        ids.add(cid)
        deps = tuple(ContractDependency(d["id"], d["interface"]) for d in item["dependencies"])
        contracts.append(SealedContract(cid, item["language"], item["specification"], deps, item["skill"]))
    if not isinstance(data.get("contracts"), list):
        raise GenerationError("Missing contracts list")


    contract_data = [
        {
            "id": c.contract_id,
            "language": c.language,
            "specification": c.specification,
            "skill": c.skill,
            "dependencies": [
                (d.contract_id, d.interface)
                for d in c.dependencies
            ],
        }
        for c in contracts
    ]

    presentation = data.get("presentation")

    fingerprint_data = (
        contract_data
        if presentation is None
        else {
            "contracts": contract_data,
            "presentation": presentation,
        }
    )

    payload = json.dumps(
        fingerprint_data,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    computed = hashlib.sha256(
        payload.encode("utf-8")
    ).hexdigest()

    if computed != data.get("fingerprint"):
        raise GenerationError("Graph fingerprint mismatch: rerun cidd build-graph")
    return tuple(contracts)


_SAFE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
_EXT = {"dart": ".dart", "python": ".py", "go": ".go"}


def generate_graph(
    graph_path: Path,
    output_dir: Path,
    provider: LLMProvider,
    *,
    structured: bool = False,
    package_name: str | None = None,
    retry_policy: RetryPolicy | None = None,
    attempt_provider: Callable[[AttemptSettings], LLMProvider] | None = None,
) -> dict:    
    if (retry_policy is None) != (attempt_provider is None):
        raise GenerationError("retry_policy and attempt_provider must be supplied together")
    try:
        package_name = resolve_package_name(
            graph_path,
            package_name,
        )
    except DartPackageError as exc:
        raise GenerationError(str(exc)) from exc

    contracts = load_verified_graph(graph_path)  # preflight before any LLM usage
    if not contracts:
        raise GenerationError("No contracts to generate")
    for c in contracts:
        if not _SAFE_ID.fullmatch(c.contract_id):
            raise GenerationError(f"Unsafe contract ID: {c.contract_id}")
        if c.language.lower() not in _EXT:
            raise GenerationError(f"Unsupported output language: {c.language}")
    # Preserve the graph fingerprint and create a unique execution ID.
    fingerprint = json.loads(
        graph_path.read_text(encoding="utf-8")
    )["fingerprint"]

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    run_dir = output_dir / run_id

    if run_dir.exists():
        raise GenerationError(
            f"Run already exists (no overwrite): {run_dir}"
        )

    recorder = PromptRecordingProvider(provider)
    worker = IsolatedWorker(
        recorder,
        structured=structured,
        package_name=package_name,
    )

    results = []
    run_dir.mkdir(parents=True, exist_ok=False)
    # Exact sealed graph provenance for safe future selective reuse.
    import shutil as _snapshot_shutil
    _snapshot_shutil.copyfile(graph_path, run_dir / "sealed-graph.json")
    print("\nCIDD 0.1 - Contract Generation", flush=True)
    print(f"Processing {len(contracts)} contracts. This may take a few minutes...\n", flush=True)
    for contract in contracts:
        start = time.perf_counter()
        entry = {"id": contract.contract_id, "status": "FAILED", "input_tokens": None,
                 "output_tokens": None, "elapsed_seconds": None}
        settings = retry_policy.first_attempt() if retry_policy else None
        feedback = None
        history = []
        contract_start = start
        while True:
            failure = None
            start = time.perf_counter()
            if settings is not None:
                entry = {"id": contract.contract_id, "status": "FAILED", "input_tokens": None,
                         "output_tokens": None, "elapsed_seconds": None}
                recorder = PromptRecordingProvider(attempt_provider(settings))
                recorder.feedback = feedback
                worker = IsolatedWorker(recorder, structured=structured, package_name=package_name)
            recorder.messages = None
            recorder.response = None

            recorder.response_path = (
                run_dir
                / "responses"
                / f"{contract.contract_id}.raw.txt"
            )

            try:
                with contract_progress(len(results) + 1, len(contracts), contract.contract_id,
                                       attempt=settings.number if settings else 1, started=contract_start):
                    result = worker.generate(contract)
                response = result.response

                from cidd.engine.worker_output import extract_worker_source

                source_content = extract_worker_source(
                    result,
                    contract,
                    require_structured=structured,
                )

                entry["input_tokens"] = response.input_tokens
                entry["output_tokens"] = response.output_tokens
                entry["elapsed_seconds"] = round(time.perf_counter() - start, 4)
                # Deterministic normalization before format validation and staging write.
                if contract.language.lower() == "dart":
                    from cidd.engine.sanitizer import sanitize_dart, SanitizationError
                    import json as _san_json
                    import re as _san_re

                    _all_ids = tuple(c.contract_id for c in contracts)

                    if package_name is not None:
                        _package_name = package_name
                    else:
                        if re.search(
                            r"(?m)^\s*import\s+['\"]",
                            source_content,
                        ):
                            raise GenerationError(
                                "Missing pubspec.yaml; cannot resolve package imports"
                            )

                        _package_name = "cidd_staging"


                    try:
                        _sanitized = sanitize_dart(
                            source_content,
                            contract_id=contract.contract_id,
                            dependencies=tuple(d.contract_id for d in contract.dependencies),
                            all_contract_ids=_all_ids,
                            package_name=_package_name,
                            allowed_external=allowed_external_imports({
                                "id": contract.contract_id,
                                "specification": contract.specification,
                            }),
                        )
                    except SanitizationError as exc:
                        # A sanitization failure is still a rejected model response.
                        # Preserve it for observability before marking FAILED.
                        _layer, _name = contract.contract_id.split(".", 1)
                        _raw_path = run_dir / "failed" / _layer / (_name + ".raw.txt")
                        _raw_path.parent.mkdir(parents=True, exist_ok=True)
                        _raw_path.write_text(response.content, encoding="utf-8")
                        entry["raw_response_path"] = _raw_path.relative_to(run_dir).as_posix()
                        raise GenerationError(f"Sanitization failed for {contract.contract_id}: {exc}") from exc
                    entry["markdown_removed"] = _sanitized.markdown_removed
                    entry["imports_rewritten"] = _sanitized.imports_rewritten
                    source = _sanitized.source.strip()
                else:
                    source = source_content.strip()
            
                if not source or source.startswith("```") or "```" in source:
                    # Preserve exactly what the provider returned, before rejecting it.
                    layer, name = contract.contract_id.split(".", 1)
                    raw_path = run_dir / "failed" / layer / (name + ".raw.txt")
                    raw_path.parent.mkdir(parents=True, exist_ok=True)
                    raw_path.write_text(response.content, encoding="utf-8")
                    entry["raw_response_path"] = raw_path.relative_to(run_dir).as_posix()
                    if recorder is not None and recorder.messages is not None:
                        prompt_path = run_dir / "failed" / layer / (name + ".prompts.txt")
                        prompt_path.write_text(
                            "------- PROMPT USED -------\n" + recorder.messages[0]
                            + "\n------- CONTEXT USED -------\n" + recorder.messages[1],
                            encoding="utf-8",
                        )
                        entry["prompt_path"] = prompt_path.relative_to(run_dir).as_posix()
                    raise GenerationError(f"Model returned empty or fenced output for {contract.contract_id}") from SourceFormatError()
                layer, name = contract.contract_id.split(".", 1)
                validate_fidelity(contract, source)
                destination = run_dir / layer / (name + _EXT[contract.language.lower()])
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(source + "\n", encoding="utf-8")
                if INCLUDE_DEBUG_CONTEXT:
                    if recorder is None or recorder.messages is None:
                        raise GenerationError("Debug prompt capture was unavailable")
                    debug_destination = run_dir / "debug" / layer / (name + _EXT[contract.language.lower()])
                    debug_destination.parent.mkdir(parents=True, exist_ok=True)
                    debug_destination.write_text(
                        debug_source(source, recorder.messages, contract.language), encoding="utf-8"
                    )
                    entry["debug_path"] = debug_destination.relative_to(run_dir).as_posix()
                entry["status"] = "GENERATED"  # not validated, compiled, or accepted
                entry["path"] = destination.relative_to(run_dir).as_posix()
                entry["source_sha256"] = hashlib.sha256(
                    destination.read_bytes()
                ).hexdigest()


            except Exception as error:
                failure = error
                entry["elapsed_seconds"] = round(
                    time.perf_counter() - start, 4
                )
                entry["error"] = f"{type(error).__name__}: {error}"

            if recorder.response is not None:
                entry["input_tokens"] = recorder.response.input_tokens
                entry["output_tokens"] = recorder.response.output_tokens

            if recorder.response_path.is_file():
                entry["raw_response_path"] = (
                    recorder.response_path.relative_to(run_dir).as_posix()
                )
            if settings is None:
                break
            diagnostic = build_generation_feedback(failure) if failure is not None else None
            if isinstance(failure, GenerationError) and failure.__cause__ is not None:
                diagnostic = build_generation_feedback(failure.__cause__)
            attempt = {"number": settings.number, "think": settings.think,
                       "status": entry["status"], "input_tokens": entry["input_tokens"],
                       "output_tokens": entry["output_tokens"],
                       "elapsed_seconds": entry["elapsed_seconds"]}
            attempt["failure_kind"] = failure_kind(failure, diagnostic)
            if diagnostic is not None:
                attempt["feedback_code"] = diagnostic.code.value
            if recorder.response_path.is_file():
                archive = run_dir / "attempts" / contract.contract_id / f"{settings.number}.raw.txt"
                archive.parent.mkdir(parents=True, exist_ok=True)
                _snapshot_shutil.copyfile(recorder.response_path, archive)
                attempt["raw_response_path"] = archive.relative_to(run_dir).as_posix()
            history.append(attempt)
            next_settings = retry_policy.after_failure(settings.number, FailureKind.VALIDATION) if diagnostic and entry["status"] == "FAILED" else None
            if next_settings is None:
                entry["attempts"] = history
                for key in ("input_tokens", "output_tokens"):
                    entry[key] = sum(a[key] for a in history) if all(a[key] is not None for a in history) else None
                entry["elapsed_seconds"] = round(time.perf_counter() - contract_start, 4)
                break
            # Do not let the next attempt inherit response data or a failed artifact.
            recorder.response_path.unlink(missing_ok=True)
            feedback = diagnostic.message
            settings = next_settings
        results.append(entry)

        # Persist an incremental manifest even if a later request fails.
        manifest = {
            "schema": "cidd.generation-run/0.1",
            "run_id": run_id,
            "graph_fingerprint": fingerprint,
            "package_name": package_name,
            "results": results,
            "attempt_metrics": summarize_attempts(results),
            "input_tokens": sum(
                x["input_tokens"] or 0 for x in results
            ),
            "output_tokens": sum(
                x["output_tokens"] or 0 for x in results
            ),
            "token_counts_complete": all(
                x["input_tokens"] is not None
                and x["output_tokens"] is not None
                for x in results
            ),
        }

        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        # CIDD LIVE PROGRESS: report completed contract.
        _progress = entry
        _tokens = (_progress.get('input_tokens') or 0) + (_progress.get('output_tokens') or 0)
        print(f"[{len(results):02d}/{len(contracts):02d}] {_progress['status']:<9} {_progress['id']:<40} {_tokens:,} tokens | {_progress['elapsed_seconds']:.2f}s", flush=True)
    return {**manifest, "run_dir": str(run_dir)}
