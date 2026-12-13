"""Managed Flutter assembly and publication, without model calls."""
from pathlib import Path
import os
from uuid import uuid4

from cidd.engine.assembly import assemble
from cidd.engine.deployment import (
    DeploymentError, _safe_path, _sha256, _is_link, _validate_report,
    authorize_bootstrap, artifact_hashes, deploy,
)
from cidd.engine.bootstrap import _is_default_counter_test

_IGNORE = {'.cidd', '.git', '.dart_tool', 'build', '.idea'}
_AUX = ('lib/main.dart', 'pubspec.yaml', 'pubspec.lock')
_TESTS = ('test/widget_test.dart', 'flutter/test/widget_test.dart')


def snapshot(root):
    result = {}
    for folder, dirs, files in os.walk(root):
        base = Path(folder)
        dirs[:] = [name for name in dirs if name not in _IGNORE]
        for name in dirs + files:
            path = base / name
            if _is_link(path):
                raise DeploymentError(f'Linked project path: {path}')
        for name in files:
            path = base / name
            if name in _IGNORE:
                continue
            if not path.is_file():
                raise DeploymentError(f'Unsupported project path: {path}')
            result[path.relative_to(root).as_posix()] = _sha256(path.read_bytes())
    return result


def managed_assemble(*, graph_path, run_dir, project, adopt_main_sha256=None,
                     staging_only=False, analyze=True):
    project = Path(project).absolute()
    lock = _safe_path(project, '.cidd/deployment.lock')
    # Exclusive creation serializes cooperating managed assemblers.
    try:
        with lock.open('x', encoding='utf-8') as stream:
            stream.write(str(os.getpid()) + '\n')
    except FileExistsError as exc:
        raise DeploymentError('Deployment lock exists; inspect before retry') from exc
    publishing = False
    try:
        before = snapshot(project)
        main_hash = before.get('lib/main.dart')
        if main_hash is None:
            raise DeploymentError('Missing lib/main.dart')
        if not authorize_bootstrap(project):
            template = _safe_path(project, '.cidd/template-main.sha256')
            recorded = template.read_text(encoding='ascii').strip() if template.is_file() else None
            if main_hash not in (recorded, adopt_main_sha256):
                raise DeploymentError('Unmanaged main.dart; inspect and authorize its exact SHA256 with --adopt-main-sha256')
        output = _safe_path(project, '.cidd/staging/' + uuid4().hex)
        report = assemble(graph_path=graph_path, run_dir=run_dir,
                          project=project, output=output, analyze=analyze,
                          managed_main_hash=main_hash)
        if staging_only or not analyze:
            return output, report, None
        _validate_report(report)
        if snapshot(project) != before:
            raise DeploymentError('Project changed during assembly')
        if report.get('validated_artifacts') != artifact_hashes(output, report):
            raise DeploymentError('Validated staging changed or hashes missing')
        retired = {}
        for rel in report['bootstrap'].get('template_tests_removed', []):
            if rel not in _TESTS or rel not in before:
                raise DeploymentError(f'Unauthorized template retirement: {rel}')
            original = _safe_path(project, rel).read_text(encoding='utf-8')
            if not _is_default_counter_test(original, report['package']):
                raise DeploymentError(f'Unrecognized template: {rel}')
            retired[rel] = before[rel]
        publishing = True
        result = deploy(project=project, staging=output, report=report,
                        auxiliary_files={rel: before.get(rel) for rel in _AUX},
                        retired_files=retired)
        publishing = False
        return output, report, result
    finally:
        # Leave a marker if publishing raised, for manual recovery/inspection.
        if not publishing:
            lock.unlink()
