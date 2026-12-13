"""Provenance-checked CIDD selective generation (experimental CLI).

python -m cidd.engine.selective --graph .cidd/contract-graph.json \
    --reuse-run .cidd/generated-runs/BASELINE --output .cidd/generated-runs
"""
from __future__ import annotations
from cidd.engine.progress import contract_progress
import argparse
import hashlib
import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from cidd.engine.worker_output import extract_worker_source

from cidd.engine.generation import (
    load_verified_graph,
    GenerationError,
    PromptRecordingProvider,
    debug_source,
    INCLUDE_DEBUG_CONTEXT,
)
from cidd.workers.isolated import IsolatedWorker
from cidd.providers.factory import create_provider
from cidd.engine.integrations import allowed_external_imports
from cidd.engine.dart_package import (
    DartPackageError,
    resolve_package_name,
    validate_package_compatibility,
)

from cidd.engine.sanitizer import (
    sanitize_dart,
    SanitizationError,
)
from typing import cast, Callable
from cidd.providers.base import LLMProvider
from cidd.engine.retry_policy import RetryPolicy, AttemptSettings, FailureKind
from cidd.engine.attempt_metrics import failure_kind, summarize_attempts
from cidd.engine.fidelity import validate_fidelity, ContractFidelityError
from cidd.engine.generation_feedback import build_generation_feedback, SourceFormatError


EXT = {'dart': '.dart', 'go': '.go', 'python': '.py'}
SAFE_ID = re.compile(r'^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$')


def signature(item: dict) -> str:
    """Hash the full worker-visible contract input, not just its name."""
    normalized = {key: item[key] for key in ('id', 'language', 'specification', 'skill', 'dependencies')}
    payload = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def verified_snapshot(run: Path) -> dict:
    path = run / 'sealed-graph.json'
    if not path.is_file():
        raise GenerationError(f'Cannot reuse {run}: sealed-graph.json missing. Generate a new baseline first.')
    old = json.loads(path.read_text(encoding='utf-8'))
    load_verified_graph(path)
    manifest_file = run / 'manifest.json'
    if not manifest_file.is_file():
        raise GenerationError(f'Missing previous manifest: {manifest_file}')
    manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    if manifest.get('graph_fingerprint') != old['fingerprint']:
        raise GenerationError('Previous manifest and sealed graph disagree')
    return old


def plan(
    current: dict,
    old: dict,
    previous_manifest: dict,
    *,
    force_contracts: set[str] | None = None,
) -> dict[str, str]:
    forced = set(force_contracts or ())

    current_ids = {
        c["id"] for c in current["contracts"]
    }

    unknown = forced - current_ids

    if unknown:
        raise GenerationError(
            "Unknown contracts requested for regeneration: "
            + ", ".join(sorted(unknown))
        )

    before = {
        c["id"]: c for c in old["contracts"]
    }

    successful = {
        e["id"]: e
        for e in previous_manifest.get("results", [])
        if e.get("status") in ("GENERATED", "REUSED")
    }

    decisions = {}

    for new in current["contracts"]:
        cid = new["id"]

        if cid in forced:
            decisions[cid] = "FORCED"
        elif cid not in before:
            decisions[cid] = "NEW"
        elif signature(new) != signature(before[cid]):
            decisions[cid] = "CHANGED"
        elif cid not in successful or not successful[cid].get("path"):
            decisions[cid] = "MISSING_SOURCE"
        else:
            decisions[cid] = "UNCHANGED"

    return decisions

def _source_path(cid: str, language: str) -> Path:
    if not SAFE_ID.fullmatch(cid) or language.lower() not in EXT:
        raise GenerationError(f'Unsafe contract identifier or language: {cid} ({language})')
    layer, name = cid.split('.', 1)
    return Path(layer) / (name + EXT[language.lower()])


def selective_generate(
    graph_path: Path,
    previous_run: Path,
    output_root: Path,
    provider,
    *,
    run_id: str | None = None,
    structured: bool = False,
    force_contracts: set[str] | None = None,
    package_name: str | None = None,
    retry_policy: RetryPolicy | None = None,
    attempt_provider: Callable[[AttemptSettings], LLMProvider] | None = None,
) -> dict:
    if (retry_policy is None) != (attempt_provider is None):
        raise GenerationError("retry_policy and attempt_provider must be supplied together")
    
    contracts = load_verified_graph(graph_path)
    current = json.loads(graph_path.read_text(encoding='utf-8'))
    old = verified_snapshot(previous_run)
    previous_manifest = json.loads((previous_run / 'manifest.json').read_text(encoding='utf-8'))

    previous_package = previous_manifest.get("package_name")

    try:
        package_name = resolve_package_name(
            graph_path,
            package_name,
        )

        if package_name is None:
            package_name = previous_package

        validate_package_compatibility(
            package_name,
            previous_package,
        )

    except DartPackageError as exc:
        raise GenerationError(str(exc)) from exc

    decisions = plan(
        current,
        old,
        previous_manifest,
        force_contracts=force_contracts,
    )

    previous_entries = {e['id']: e for e in previous_manifest.get('results', [])}
    run_id = run_id or datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', run_id):
        raise GenerationError('Invalid run id')
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    # Snapshot the exact verified current graph before any model call.
    shutil.copyfile(graph_path, run_dir / 'sealed-graph.json')

    recording_provider = PromptRecordingProvider(provider)

    worker = IsolatedWorker(
        recording_provider,
        structured=structured,
        package_name=package_name,
    )

    results = []
    print("\nCIDD 0.1 - Contract Generation", flush=True)
    print(f"Processing {len(contracts)} contracts. This may take a few minutes...\n", flush=True)
    for contract in contracts:
        cid = contract.contract_id
        target_rel = _source_path(cid, contract.language)
        target = run_dir / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        start = time.perf_counter()
        item = {'id': cid, 'status': 'FAILED', 'decision': decisions[cid],
                'contract_hash': signature(next(x for x in current['contracts'] if x['id'] == cid)),
                'input_tokens': 0, 'output_tokens': 0, 'elapsed_seconds': 0.0}

        recording_provider.messages = None
        recording_provider.response = None
        recording_provider.response_path = None
        recording_provider.feedback = None
        reuse_feedback = None

        try:
            if decisions[cid] == 'UNCHANGED':
                old_entry = previous_entries[cid]
                previous_rel = Path(old_entry['path'])
                if previous_rel.is_absolute() or '..' in previous_rel.parts:
                    raise GenerationError(f'Unsafe previous path for {cid}')
                old_path = previous_run / previous_rel
                if not old_path.is_file():
                    raise GenerationError(f'Previous source missing for {cid}: {old_path}')

                # Verify source integrity before reusing an implementation.
                expected_hash = old_entry.get("source_sha256")

                if not expected_hash:
                    raise GenerationError(
                        f"Previous source hash missing: {cid}"
                    )

                content = old_path.read_bytes()
                actual_hash = hashlib.sha256(content).hexdigest()

                if actual_hash != expected_hash:
                    raise GenerationError(
                        f"Previous source modified: {cid}"
                    )


                if (
                    contract.language.lower() == "dart"
                    and package_name is not None
                ):
                    try:
                        checked = sanitize_dart(
                            content.decode("utf-8"),
                            contract_id=cid,
                            dependencies=tuple(
                                d.contract_id
                                for d in contract.dependencies
                            ),
                            all_contract_ids=tuple(
                                c.contract_id for c in contracts
                            ),
                            package_name=package_name,
                            allowed_external=allowed_external_imports({
                                "id": contract.contract_id,
                                "specification": contract.specification,
                            }),
                        )

                    except SanitizationError as exc:
                        raise GenerationError(
                            f"Previous Dart source is incompatible "
                            f"with package {package_name}: {cid}: {exc}"
                        ) from exc

                    if checked.imports_rewritten:
                        raise GenerationError(
                            f"Previous Dart source requires import "
                            f"rewrites: {cid}"
                        )



                try:
                    validate_fidelity(contract, content.decode('utf-8'))
                except ContractFidelityError as exc:
                    item['decision'] = 'FIDELITY_INVALID'
                    reuse_feedback = build_generation_feedback(exc).message
                else:
                    target.write_bytes(content)
                    item.update(status='REUSED', origin_run=previous_run.name, origin_path=previous_rel.as_posix())
            if item['status'] != 'REUSED':
                settings = retry_policy.first_attempt() if retry_policy else None
                feedback = reuse_feedback
                recording_provider.feedback = feedback
                history = []
                while True:
                    attempt_start = time.perf_counter()
                    failure = None
                    if settings is not None:
                        recording_provider = PromptRecordingProvider(attempt_provider(settings))
                        recording_provider.feedback = feedback
                        worker = IsolatedWorker(recording_provider, structured=structured, package_name=package_name)
                    try:
                        recording_provider.response_path = (
                            run_dir
                            / "responses"
                            / f"{cid}.raw.txt"
                        )

                        with contract_progress(len(results) + 1, len(contracts), cid,
                                               attempt=settings.number if settings else 1, started=start):
                            result = worker.generate(contract)
                        response = result.response

                        item['input_tokens'] = response.input_tokens
                        item['output_tokens'] = response.output_tokens

                        worker_source = extract_worker_source(
                            result,
                            contract,
                            require_structured=structured,
                        )


                        if contract.language.lower() == "dart":

                            if package_name is None:
                                raise GenerationError(
                                    "Dart selective generation requires "
                                    "--package-name or a valid pubspec.yaml"
                                )

                            source = sanitize_dart(
                                worker_source,
                                contract_id=cid,
                                dependencies=tuple(
                                    d.contract_id
                                    for d in contract.dependencies
                                ),
                                all_contract_ids=tuple(
                                    c.contract_id for c in contracts
                                ),
                                package_name=package_name,
                                allowed_external=allowed_external_imports({
                                    "id": contract.contract_id,
                                    "specification": contract.specification,
                                }),
                            ).source.strip()

                        else:
                            source = worker_source.strip()


                        if not source or '```' in source:
                            raise GenerationError('Invalid source output') from SourceFormatError()
                        validate_fidelity(contract, source)

                    except Exception as exc:
                        failure = exc
                    if settings is None:
                        if failure is not None:
                            raise failure
                        break
                    diagnostic = build_generation_feedback(failure) if failure is not None else None
                    if isinstance(failure, GenerationError) and failure.__cause__ is not None:
                        diagnostic = build_generation_feedback(failure.__cause__)
                    response = recording_provider.response
                    attempt = {
                        "number": settings.number, "think": settings.think,
                        "status": "FAILED" if failure is not None else "GENERATED",
                        "input_tokens": response.input_tokens if response is not None else None,
                        "output_tokens": response.output_tokens if response is not None else None,
                        "elapsed_seconds": round(time.perf_counter() - attempt_start, 4),
                    }
                    attempt["failure_kind"] = failure_kind(failure, diagnostic)
                    if diagnostic is not None:
                        attempt["feedback_code"] = diagnostic.code.value
                    raw = recording_provider.response_path
                    if raw is not None and raw.is_file():
                        archive = run_dir / "attempts" / cid / f"{settings.number}.raw.txt"
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(raw, archive)
                        attempt["raw_response_path"] = archive.relative_to(run_dir).as_posix()
                    history.append(attempt)
                    item["attempts"] = history
                    for key in ("input_tokens", "output_tokens"):
                        item[key] = sum(a[key] for a in history) if all(a[key] is not None for a in history) else None
                    next_settings = retry_policy.after_failure(settings.number, FailureKind.VALIDATION) if diagnostic is not None else None
                    if next_settings is None:
                        if failure is not None:
                            raise failure
                        break
                    if raw is not None:
                        raw.unlink(missing_ok=True)
                    feedback = diagnostic.message
                    settings = next_settings

                target.write_text(source + '\n', encoding='utf-8')

                messages = cast(
                    tuple[str, str] | None,
                    recording_provider.messages,
                )

                if INCLUDE_DEBUG_CONTEXT and messages is not None:
                    debug_path = (
                        run_dir
                        / "debug"
                        / target_rel.parent
                        / (target_rel.stem + ".prompt.txt")
                    )

                    debug_path.parent.mkdir(parents=True, exist_ok=True)

                    system_prompt, user_prompt = messages

                    debug_path.write_text(
                        "=== SYSTEM PROMPT ===\n"
                        + system_prompt
                        + "\n\n=== USER CONTEXT ===\n"
                        + user_prompt,
                        encoding="utf-8",
                    )

                    item["debug_prompt_path"] = debug_path.relative_to(run_dir).as_posix()

                item['status'] = 'GENERATED'

            item['path'] = target_rel.as_posix()
            item['source_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()

        except Exception as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"

        finally:
            if recording_provider.response is not None and "attempts" not in item:
                item["input_tokens"] = (
                    recording_provider.response.input_tokens
                )
                item["output_tokens"] = (
                    recording_provider.response.output_tokens
                )

            raw_path = recording_provider.response_path

            if raw_path is not None and raw_path.is_file():
                item["raw_response_path"] = (
                    raw_path.relative_to(run_dir).as_posix()
                )

            if "response" in locals():
                del response


            item['elapsed_seconds'] = round(time.perf_counter() - start, 4)
            results.append(item)


            manifest = {
                "schema": "cidd.generation-run/0.1",
                "run_id": run_id,
                "graph_fingerprint": current["fingerprint"],
                "package_name": package_name,
                "results": results,
                "attempt_metrics": summarize_attempts(results),
                "input_tokens": sum(
                    x.get("input_tokens") or 0 for x in results
                ),
                "output_tokens": sum(
                    x.get("output_tokens") or 0 for x in results
                ),
                "token_counts_complete": all(
                    x.get("status") != "FAILED"
                    and x.get("input_tokens") is not None
                    and x.get("output_tokens") is not None for x in results
                ),
            }

            (run_dir / 'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            # CIDD LIVE PROGRESS: report completed contract.
            _progress = item
            _tokens = (_progress.get('input_tokens') or 0) + (_progress.get('output_tokens') or 0)
            print(f"[{len(results):02d}/{len(contracts):02d}] {_progress['status']:<9} {_progress['id']:<40} {_tokens:,} tokens | {_progress['elapsed_seconds']:.2f}s", flush=True)
    return {**manifest, 'run_dir':str(run_dir)}


def main():
    parser = argparse.ArgumentParser(description='Selective CIDD generation with strict sealed-graph provenance')
    parser.add_argument('--graph',type=Path,default=Path('.cidd/contract-graph.json'))
    parser.add_argument('--reuse-run',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('.cidd/generated-runs'))

    parser.add_argument(
        '--provider',
        choices=('ollama', 'meta'),
        default='ollama',
    )
    parser.add_argument('--model', default=None)

    args = parser.parse_args()

    report = selective_generate(
        args.graph,
        args.reuse_run,
        args.output,
        create_provider(
            provider=args.provider,
            model=args.model,
        ),
    )

    for entry in report['results']:
        print(entry['status'],entry['id'],entry['decision'],entry.get('error',''))
    print('Run:',report['run_dir'],'tokens:',report['input_tokens']+report['output_tokens'])
    if any(e['status']=='FAILED' for e in report['results']):
        raise SystemExit(1)

if __name__ == '__main__':
    main()
