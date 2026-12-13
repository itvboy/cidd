"""Project-local configuration and managed artifact lifecycle."""
import os
import re
import shutil
import subprocess
import tempfile
import json
from pathlib import Path
import yaml

DEFAULTS = dict(provider='ollama', model='qwen4:cidd-baseline', timeout=900,
                warmup=True, warmup_timeout=1200, structured=True, auto_retry=True)


def discover(start):
    for root in (start.resolve(), *start.resolve().parents):
        if (root / '.cidd/config.yaml').is_file():
            return root
    return None


def validate_settings(settings):
    import math
    if set(settings) != set(DEFAULTS):
        raise ValueError('Unknown or missing configuration settings')
    if settings['provider'] not in ('ollama', 'meta') or not isinstance(settings['model'], str) or not settings['model'].strip():
        raise ValueError('Invalid provider or model')
    for key in ('timeout', 'warmup_timeout'):
        value = settings[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'{key} must be positive and finite')
    for key in ('warmup', 'structured', 'auto_retry'):
        if type(settings[key]) is not bool:
            raise ValueError(f'{key} must be true or false')
    if settings['provider'] != 'ollama' and (settings['warmup'] or settings['structured']):
        raise ValueError('Warmup and structured generation require Ollama')
    if settings['auto_retry'] and not settings['structured']:
        raise ValueError('Auto retry requires structured generation')


def read_config(root):
    data = yaml.safe_load((root / '.cidd/config.yaml').read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('settings'), dict):
        raise ValueError('Invalid project configuration')
    validate_settings(data['settings'])
    return data['settings']


def write_config(root, settings):
    validate_settings(settings)
    folder = root / '.cidd'
    folder.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as f:
        path = Path(f.name)
        yaml.safe_dump({'version': 1, 'settings': settings}, f, sort_keys=False)
    try:
        os.replace(path, folder / 'config.yaml')
    finally:
        path.unlink(missing_ok=True)


def init_flutter(root, settings):
    validate_settings(settings)
    if not re.fullmatch(r'[a-z][a-z0-9_]*', root.name):
        raise ValueError('Directory name must be a valid Dart package name')
    if any(root.iterdir()):
        raise ValueError('Initialization requires an empty directory')
    flutter = shutil.which('flutter') or shutil.which('flutter.bat')
    if not flutter:
        raise ValueError('Flutter executable not found on PATH')
    # Stage outside the target so a failed Flutter invocation leaves it untouched.
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        stage = Path(temp) / root.name
        subprocess.run([flutter, 'create', '--no-pub', '--project-name', root.name, str(stage)], check=True)
        if not (stage / 'pubspec.yaml').is_file():
            raise ValueError('Flutter did not create a pubspec.yaml')
        (stage / 'genome').mkdir()
        genome = {'genome': '0.1', 'project': {'name': root.name, 'template': 'flutter', 'language': 'dart', 'description': 'Define product requirements here.'}, 'domain': {'entities': []}, 'application': {'use_cases': []}, 'infrastructure': {'persistence': []}, 'presentation': {'framework': 'flutter', 'screens': []}}
        (stage / 'genome/genome.yaml').write_text(yaml.safe_dump(genome, sort_keys=False), encoding='utf-8')
        (stage / 'specs').mkdir()
        write_config(stage, settings)
        from cidd.engine.deployment import _sha256
        main = stage / 'lib/main.dart'
        if main.is_file():
            (stage / '.cidd/template-main.sha256').write_text(
                _sha256(main.read_bytes()) + '\n', encoding='ascii')
        # Ignore generated artifacts, not project configuration.
        with (stage / '.gitignore').open('a', encoding='utf-8') as f:
            f.write('\n/.cidd/contract-graph.json\n/.cidd/generated-runs/\n/.cidd/assembled/\n/.cidd/staging/\n/.cidd/rollback/\n/.cidd/deployment.lock\n')
        for child in stage.iterdir():
            if (root / child.name).exists():
                raise ValueError('Target changed during initialization')
        for child in stage.iterdir():
            shutil.move(str(child), str(root / child.name))


def latest_run(root):
    folder = root / '.cidd/generated-runs'
    for path in sorted(folder.glob('*/manifest.json'), reverse=True):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('results') and (path.parent / 'sealed-graph.json').is_file():
                return path.parent
        except (OSError, ValueError, AttributeError):
            continue
    return None


def reset(root, confirmed=False):
    folder = root / '.cidd'
    if (folder / 'deployment.lock').exists():
        raise ValueError('Deployment lock exists; inspect before reset')
    targets = [folder / name for name in ('contract-graph.json', 'generated-runs', 'assembled', 'staging')]
    if folder.is_symlink() or any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction()) for p in [folder, *targets]):
        raise ValueError('Refusing to reset linked artifact paths')
    if confirmed:
        for path in targets:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
    return targets
