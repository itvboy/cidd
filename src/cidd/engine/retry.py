"""One bounded, isolated feedback regeneration with strict provenance.

No source patching: only a full replacement of contracts with analyzer errors.
"""
from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import time

from cidd.engine.generation import (
    load_verified_graph,
    GenerationError,
    PromptRecordingProvider,
)

from cidd.engine.selective import verified_snapshot, signature, _source_path
from cidd.engine.feedback import route_feedback
from cidd.engine.sanitizer import sanitize_dart
from cidd.workers.isolated import IsolatedWorker
from cidd.providers.factory import create_provider
from cidd.engine.assembly import assemble
from cidd.providers.base import LLMProvider, LLMResponse
from cidd.engine.integrations import allowed_external_imports
from cidd.engine.worker_output import extract_worker_source

from cidd.workers.response_schema import (
    WORKER_RESPONSE_SCHEMA,
)

def _json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


class FeedbackProvider(LLMProvider):
    """Append validation feedback without modifying the sealed contract."""

    def __init__(self, upstream: LLMProvider, feedback: str) -> None:
        self.upstream = upstream
        self.feedback = feedback

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMResponse:
        return self.upstream.generate(
            system_prompt,
            user_prompt
            + "\n\nVALIDATION FEEDBACK (FOR THIS CONTRACT ONLY):\n"
            + self.feedback
            + "\nRegenerate the entire contract source. Do not patch previous code.",
        )

def route_architecture_feedback(
    graph: dict,
    feedback_path: Path,
) -> dict:
    """Load and validate isolated architecture feedback."""
    feedback = _json(feedback_path)

    if feedback.get("schema") != "cidd.architecture-feedback/0.1":
        raise GenerationError("Unsupported architecture feedback schema")

    if feedback.get("graph_fingerprint") != graph["fingerprint"]:
        raise GenerationError("Architecture feedback graph mismatch")

    valid_ids = {c["id"] for c in graph["contracts"]}
    affected = feedback.get("affected_contracts")

    if not isinstance(affected, list) or not affected:
        raise GenerationError("Architecture feedback must contain affected contracts")

    ids = [entry.get("id") for entry in affected]
    if len(ids) != len(set(ids)) or any(cid not in valid_ids for cid in ids):
        raise GenerationError("Invalid or duplicate affected contract")

    for entry in affected:
        if not isinstance(entry.get("feedback"), str) or not entry["feedback"].strip():
            raise GenerationError("Empty architecture feedback")

    return feedback

def retry_once(
    graph_path: Path,
    run_path: Path,
    report_path: Path | None,
    output_root: Path,
    project: Path,
    provider,
    *,
    architecture_feedback_path: Path | None = None,
    run_id: str | None = None,
    analyze: bool = True,
    structured: bool = False,
):
    contracts = load_verified_graph(graph_path)
    graph = _json(graph_path)
    prior_graph = verified_snapshot(run_path)
    if prior_graph['fingerprint'] != graph['fingerprint']:
        raise GenerationError('Feedback retry requires identical sealed graph to source run')
    previous_manifest = _json(run_path / 'manifest.json')
    if architecture_feedback_path is not None:
        feedback = route_architecture_feedback(
            graph,
            architecture_feedback_path,
        )
    else:
        if report_path is None:
            raise GenerationError("Assembly report required")
    if architecture_feedback_path is not None:
        feedback = route_architecture_feedback(
            graph,
            architecture_feedback_path,
        )
    else:
        if report_path is None:
            raise GenerationError(
                "Assembly report required for analyzer feedback"
            )

        report = _json(report_path)
        feedback = route_feedback(graph, report)

    affected = {x['id']: x['feedback'] for x in feedback['affected_contracts']}
    if not affected:
        raise GenerationError('No actionable analyzer errors in report')
    prev = {x['id']: x for x in previous_manifest['results']}
    package_match = re.search(r'(?m)^name:\s*([a-z][a-z0-9_]*)\s*(?:#.*)?$', (project / 'pubspec.yaml').read_text(encoding='utf-8'))
    if not package_match:
        raise GenerationError('Project pubspec.yaml with valid package name required')
    package = package_match.group(1)
    previous_package = previous_manifest.get("package_name")

    if previous_package is not None and previous_package != package:
        raise GenerationError(
            "Feedback retry requires the same Dart package "
            "as the original generation run"
        )

    run_id = run_id or datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', run_id):
        raise GenerationError('Unsafe run ID')
    target_run = output_root / run_id
    target_run.mkdir(parents=True, exist_ok=False)
    shutil.copy2(graph_path, target_run / 'sealed-graph.json')
    results = []
    for contract in contracts:
        cid = contract.contract_id
        rel = _source_path(cid, contract.language)
        dest = target_run / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        item: dict[str, object] = dict(id=cid, status='FAILED', decision='FEEDBACK_RETRY' if cid in affected else 'UNCHANGED',
                    contract_hash=signature(next(c for c in graph['contracts'] if c['id'] == cid)),
                    input_tokens=0, output_tokens=0, elapsed_seconds=0.0)

        start = time.perf_counter()
        recorder = None

        if cid in affected:
            item["input_tokens"] = None
            item["output_tokens"] = None

        try:
            if cid not in affected:
                old_entry = prev.get(cid, {})
                if old_entry.get('status') not in ('GENERATED', 'REUSED') or not old_entry.get('path'):
                    raise GenerationError(f'Cannot reuse unsuccessful/missing prior contract: {cid}')
                old_rel = Path(old_entry['path'])
                if old_rel.is_absolute() or '..' in old_rel.parts or old_rel != rel:
                    raise GenerationError(f'Unsafe or mismatched source path: {cid}')
                src = run_path / old_rel
                data = src.read_bytes()
                if old_entry.get('source_sha256') and hashlib.sha256(data).hexdigest() != old_entry['source_sha256']:
                    raise GenerationError(f'Modified source: {cid}')
                dest.write_bytes(data)
                item.update(status='REUSED', origin_run=run_path.name, origin_path=old_rel.as_posix())
            else:
                recorder = PromptRecordingProvider(
                    FeedbackProvider(provider, affected[cid])
                )

                recorder.response_path = (
                    target_run
                    / "responses"
                    / f"{cid}.raw.txt"
                )

                worker_result = IsolatedWorker(
                    recorder,
                    structured=structured,
                    package_name=package,
                ).generate(contract)

                response = worker_result.response

                item['input_tokens'] = response.input_tokens
                item['output_tokens'] = response.output_tokens

                source = extract_worker_source(
                    worker_result,
                    contract,
                    require_structured=structured,
                )


                if contract.language.lower() == 'dart':
                    source = sanitize_dart(source, contract_id=cid,
                        dependencies=tuple(d.contract_id for d in contract.dependencies),
                        all_contract_ids=tuple(c.contract_id for c in contracts), package_name=package,
                        allowed_external=allowed_external_imports({
                            "id": contract.contract_id,
                            "specification": contract.specification,
                        }),
                    ).source
                else:
                    source = source.strip() + '\n'
                if not source.strip() or '```' in source:
                    raise GenerationError('Empty or ambiguous LLM output')
                dest.write_text(source, encoding='utf-8')
                item['status'] = 'GENERATED'
            item['path'] = rel.as_posix()
            item['source_sha256'] = hashlib.sha256(dest.read_bytes()).hexdigest()

        except Exception as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"

        finally:
            if recorder is not None:
                if recorder.response is not None:
                    item["input_tokens"] = (
                        recorder.response.input_tokens
                    )

                    item["output_tokens"] = (
                        recorder.response.output_tokens
                    )

                    item["done_reason"] = recorder.response.done_reason
                    item["model"] = recorder.response.model
                    item["duration_ns"] = recorder.response.duration_ns

                raw_path = recorder.response_path

                if raw_path is not None and raw_path.is_file():
                    item["raw_response_path"] = (
                        raw_path.relative_to(target_run).as_posix()
                    )

                    item["raw_response_sha256"] = hashlib.sha256(
                        raw_path.read_bytes()
                    ).hexdigest()

            item["elapsed_seconds"] = round(
                time.perf_counter() - start,
                4,
            )

            results.append(item)

    manifest = dict(schema='cidd.generation-run/0.1', graph_fingerprint=graph['fingerprint'],
        results=results, input_tokens=sum(x['input_tokens'] or 0 for x in results),
        output_tokens=sum(x['output_tokens'] or 0 for x in results),

        token_counts_complete=all(
            x["input_tokens"] is not None
            and x["output_tokens"] is not None
            for x in results
        ),

        feedback_source=str(architecture_feedback_path or report_path), retry_attempt=1)
    manifest["package_name"] = package
    manifest["structured"] = structured
    manifest["run_id"] = run_id
    (target_run / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    assembly_result = None
    if all(x['status'] != 'FAILED' for x in results):
        assembly_result = assemble(graph_path, target_run, project, project / '.cidd' / 'assembled' / run_id, analyze=analyze)
    return {'run_dir': str(target_run), 'manifest': manifest, 'assembly': assembly_result}


def main():
    p = argparse.ArgumentParser(description='One isolated, bounded analyzer-feedback retry')
    p.add_argument('--graph', type=Path, required=True)
    p.add_argument('--run', type=Path, required=True, help='Previous run, with sealed-graph.json')
    p.add_argument('--project', type=Path, required=True)
    p.add_argument('--output', type=Path, default=Path('.cidd/generated-runs'))
    p.add_argument('--model', required=True)
    p.add_argument('--report', type=Path)
    p.add_argument('--architecture-feedback', type=Path)
    p.add_argument(
        '--structured',
        action='store_true',
        help='Use the structured worker response protocol',
    )

    args = p.parse_args()
    if bool(args.report) == bool(args.architecture_feedback):
        p.error(
            "Specify exactly one of --report or --architecture-feedback"
        )

    result = retry_once(
        args.graph,
        args.run,
        args.report,
        args.output,
        args.project,
        create_provider(
            provider="ollama",
            model=args.model,
            response_schema=(
                WORKER_RESPONSE_SCHEMA
                if args.structured
                else None
            ),
        ),

        architecture_feedback_path=args.architecture_feedback,
        structured=args.structured,
    )

    for e in result['manifest']['results']:
        print(e['status'], e['id'], e['decision'], e.get('error',''))
    print('New run:', result['run_dir'])
    print('Tokens:', result['manifest']['input_tokens'] + result['manifest']['output_tokens'])
    if result['assembly']:
        print('Analyzer:', result['assembly']['analyzer']['status'])
    if any(e['status']=='FAILED' for e in result['manifest']['results']) or not result['assembly'] or result['assembly']['analyzer']['status']!='PASS':
        raise SystemExit(1)

if __name__ == '__main__':
    main()
