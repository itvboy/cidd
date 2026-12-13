import json
from pathlib import Path
from unittest.mock import patch
import pytest
from cidd.cli import main
from cidd.engine import project
from cidd.genome.parser import load_genome
from cidd.genome.validator import validate_genome


def cli(monkeypatch, *args):
    monkeypatch.setattr('sys.argv', ['cidd', *args])
    main()


@pytest.fixture
def root(tmp_path):
    path = tmp_path / 'radar_botanero'
    path.mkdir()
    return path


def fake_flutter(command, check):
    dest = Path(command[-1]); dest.mkdir()
    (dest / 'pubspec.yaml').write_text('name: radar_botanero\n')
    (dest / 'lib').mkdir()
    (dest / 'lib/main.dart').write_text('void main() {}')


def test_init(root, monkeypatch):
    monkeypatch.chdir(root)
    with patch('cidd.engine.project.shutil.which', return_value='flutter'), patch('cidd.engine.project.subprocess.run', side_effect=fake_flutter):
        cli(monkeypatch, 'init', 'flutter')
    assert project.read_config(root) == project.DEFAULTS
    validate_genome(load_genome(root / 'genome/genome.yaml'))
    cli(monkeypatch, 'validate')
    assert (root / 'lib/main.dart').exists()


def test_init_refuses_existing(root):
    (root / 'keep.txt').write_text('keep')
    with pytest.raises(ValueError, match='empty'):
        project.init_flutter(root, project.DEFAULTS)
    assert (root / 'keep.txt').read_text() == 'keep'


def test_config_and_discovery(root, monkeypatch):
    project.write_config(root, project.DEFAULTS)
    child = root / 'lib'; child.mkdir(); monkeypatch.chdir(child)
    cli(monkeypatch, 'config', '--set', 'timeout', '600', '--set', 'warmup', 'false')
    assert project.read_config(root)['timeout'] == 600
    assert project.read_config(root)['warmup'] is False
    with pytest.raises(SystemExit):
        cli(monkeypatch, 'config', '--set', 'timeout', '-1')
    assert project.read_config(root)['timeout'] == 600


def test_reset_preserves_sources(root, monkeypatch):
    project.write_config(root, project.DEFAULTS); monkeypatch.chdir(root)
    (root / 'genome').mkdir(); (root / 'lib').mkdir()
    (root / 'specs').mkdir(); (root / '.cidd/generated-runs').mkdir()
    (root / '.cidd/contract-graph.json').write_text('{}')
    cli(monkeypatch, 'reset')
    assert (root / '.cidd/generated-runs').exists()
    cli(monkeypatch, 'reset', '--yes')
    assert not (root / '.cidd/generated-runs').exists()
    assert not (root / '.cidd/contract-graph.json').exists()
    for name in ('genome','lib','specs','.cidd/config.yaml'):
        assert (root / name).exists()


def test_generate_uses_project_and_explicit_override(root, monkeypatch):
    project.write_config(root, {**project.DEFAULTS, 'warmup':False})
    (root / 'pubspec.yaml').write_text('name: radar_botanero\n')
    child = root / 'lib'; child.mkdir(); monkeypatch.chdir(child)
    out = root / '.cidd/generated-runs/20261212'; out.mkdir(parents=True)
    (out / 'manifest.json').write_text('{}')
    report = {'run_dir':str(out),'results':[{'status':'GENERATED'}],'input_tokens':0,'output_tokens':0}
    with patch('cidd.cli.create_provider') as provider, patch('cidd.cli.generate_graph', return_value=report) as gen:
        cli(monkeypatch, 'generate','--timeout','700','--no-auto-retry')
    assert provider.call_args.kwargs['timeout'] == 700
    assert gen.call_args.args[:2] == (root / '.cidd/contract-graph.json',root / '.cidd/generated-runs')
    assert gen.call_args.kwargs['package_name'] == 'radar_botanero'
    assert 'retry_policy' not in gen.call_args.kwargs


def test_assemble_resolves_latest(root, monkeypatch):
    project.write_config(root, project.DEFAULTS); monkeypatch.chdir(root)
    run = root / '.cidd/generated-runs/20261212'; run.mkdir(parents=True)
    (run / 'manifest.json').write_text(json.dumps({'results':[{'status':'GENERATED'}]}))
    (run / 'sealed-graph.json').write_text('{}')
    result = {'contracts':[], 'bootstrap':{'status':'PASS'},'pub_get':{'status':'PASS'},'analyzer':{'status':'PASS'}}
    with patch('cidd.cli.managed_assemble', return_value=(root / '.cidd/staging/mock', result, None)) as asm:
        cli(monkeypatch, 'assemble')
    assert asm.call_args.kwargs['run_dir'] == run
    assert asm.call_args.kwargs['project'] == root
    assert asm.call_args.kwargs['staging_only'] is False


def test_automatic_reuse(root, monkeypatch):
    project.write_config(root, {**project.DEFAULTS, 'warmup':False})
    (root / 'pubspec.yaml').write_text('name: radar_botanero\n')
    monkeypatch.chdir(root)
    previous = root / '.cidd/generated-runs/20261211'; previous.mkdir(parents=True)
    (previous / 'sealed-graph.json').write_text('{}')
    (previous / 'manifest.json').write_text(json.dumps({'results':[{'status':'GENERATED'}], 'model':project.DEFAULTS['model'], 'provider':'ollama', 'package_name':'radar_botanero', 'generation_configuration':{'structured':True,'auto_retry':True}}))
    out = root / '.cidd/generated-runs/20261212'; out.mkdir()
    (out / 'manifest.json').write_text('{}')
    report = {'run_dir':str(out),'results':[{'status':'GENERATED'}],'input_tokens':0,'output_tokens':0}
    with patch('cidd.cli.create_provider'), patch('cidd.cli.selective_generate', return_value=report) as gen:
        cli(monkeypatch, 'generate')
    assert gen.call_args.args[1] == previous


def test_build_graph_default_paths(root, monkeypatch):
    project.write_config(root, project.DEFAULTS); monkeypatch.chdir(root)
    with patch('cidd.cli.load_genome', return_value={}) as load, patch('cidd.cli.validate_genome'), patch('cidd.cli.create_provider'), patch('cidd.cli.expand_repository_contracts', return_value=({}, [])), patch('cidd.cli.build_graph') as build, patch('cidd.cli.write_graph') as write:
        cli(monkeypatch, 'build-graph')
    assert load.call_args.args[0] == root / 'genome/genome.yaml'
    assert write.call_args.args[1] == root / '.cidd/contract-graph.json'
