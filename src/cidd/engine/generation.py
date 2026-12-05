"""Graph-verified generation into a staging area. Never alters application sources."""
from __future__ import annotations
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
from cidd.engine.integrations import allowed_external_imports
from cidd.engine.worker_output import extract_worker_source

# Local debugging; never affects the model's input or generated source.
INCLUDE_DEBUG_CONTEXT = True


class PromptRecordingProvider(LLMProvider):
    """Capture prompts and persist original provider responses."""

    def __init__(self, delegate: LLMProvider):
        self.delegate = delegate
        self.messages: tuple[str, str] | None = None
        self.response_path: Path | None = None
        self.response = None

    def generate(self, system_prompt: str, user_prompt: str):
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
) -> dict:    
    if package_name is not None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", package_name):
            raise GenerationError("Invalid Dart package name")
        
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
        recorder.messages = None
        recorder.response = None

        recorder.response_path = (
            run_dir
            / "responses"
            / f"{contract.contract_id}.raw.txt"
        )

        try:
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
                    _pubspec = graph_path.parent.parent / "pubspec.yaml"

                    if _pubspec.is_file():
                        _name_match = _san_re.search(
                            r"(?m)^name:\s*([a-z][a-z0-9_]*)\s*$",
                            _pubspec.read_text(encoding="utf-8"),
                        )

                        if not _name_match:
                            raise GenerationError(
                                "Cannot read Dart package name from pubspec.yaml"
                            )

                        _package_name = _name_match.group(1)

                    else:
                        if _san_re.search(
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
                raise GenerationError(f"Model returned empty or fenced output for {contract.contract_id}")
            layer, name = contract.contract_id.split(".", 1)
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
        results.append(entry)

        # Persist an incremental manifest even if a later request fails.
        manifest = {"schema": "cidd.generation-run/0.1",  "run_id": run_id, "graph_fingerprint": fingerprint,
                    "results": results, "input_tokens": sum(x["input_tokens"] or 0 for x in results),
                    "output_tokens": sum(x["output_tokens"] or 0 for x in results),
                    "token_counts_complete": all(x["input_tokens"] is not None and x["output_tokens"] is not None for x in results)}
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        # CIDD LIVE PROGRESS: report completed contract.
        _progress = entry
        _tokens = (_progress.get('input_tokens') or 0) + (_progress.get('output_tokens') or 0)
        print(f"[{len(results):02d}/{len(contracts):02d}] {_progress['status']:<9} {_progress['id']:<40} {_tokens:,} tokens", flush=True)
    return {**manifest, "run_dir": str(run_dir)}
