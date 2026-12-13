"""Managed orchestration tests with simulated Flutter validation."""
from pathlib import Path
import pytest
from cidd.engine import managed
from cidd.engine.deployment import DeploymentError, artifact_hashes, _sha256


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path / 'app'
    (root / '.cidd').mkdir(parents=True)
    (root / 'lib').mkdir()
    (root / 'lib/main.dart').write_text('class MyApp {} class MyHomePage {}')
    (root / 'pubspec.yaml').write_text('name: app\n')
    main_hash = _sha256((root / 'lib/main.dart').read_bytes())
    (root / '.cidd/template-main.sha256').write_text(main_hash)
    def fake_assemble(**kwargs):
        stage = kwargs['output']
        (stage / 'lib/domain').mkdir(parents=True)
        (stage / 'lib/domain/item.dart').write_text('class Item {}')
        (stage / 'lib/main.dart').write_text('void main() {}')
        (stage / 'pubspec.yaml').write_text('name: app\n')
        (stage / 'pubspec.lock').write_text('packages: {}\n')
        report = {'schema': 'cidd.assembly-report/0.1', 'package': 'app',
                  'graph_fingerprint': 'example',
                  'contracts': [{'id': 'domain.Item', 'path': 'lib/domain/item.dart', 'status': 'ASSEMBLED'}],
                  'bootstrap': {'status': 'PASS', 'template_tests_removed': []},
                  'pub_get': {'status': 'PASS'}, 'analyzer': {'status': 'PASS'}}
        report['validated_artifacts'] = artifact_hashes(stage, report)
        return report
    monkeypatch.setattr(managed, 'assemble', fake_assemble)
    return root, fake_assemble


def run(root, **kw):
    return managed.managed_assemble(project=root, graph_path=root/'graph.json', run_dir=root/'run', **kw)


def test_first_and_second_deployment(fixture):
    root, _ = fixture
    _, _, result = run(root)
    assert result['status'] == 'PASS'
    assert (root/'lib/main.dart').read_text() == 'void main() {}'
    _, _, result = run(root)
    assert result['status'] == 'PASS'
    assert not (root/'.cidd/deployment.lock').exists()


def test_staging_only(fixture):
    root, _ = fixture
    stage, _, result = run(root, staging_only=True)
    assert stage.is_dir() and result is None
    assert not (root/'lib/domain/item.dart').exists()


def test_unmanaged_main_requires_explicit_hash(fixture):
    root, _ = fixture
    (root/'.cidd/template-main.sha256').unlink()
    with pytest.raises(DeploymentError, match='Unmanaged main'):
        run(root)
    expected = _sha256((root/'lib/main.dart').read_bytes())
    assert run(root, adopt_main_sha256=expected)[2]['status'] == 'PASS'


def test_analyzer_failure_no_publication(fixture, monkeypatch):
    root, fake = fixture
    def fail(**kwargs):
        report = fake(**kwargs)
        report['analyzer']['status'] = 'FAIL'
        return report
    monkeypatch.setattr(managed, 'assemble', fail)
    with pytest.raises(DeploymentError, match='analyzer'):
        run(root)
    assert not (root/'lib/domain/item.dart').exists()


def test_staged_mutation_no_publication(fixture, monkeypatch):
    root, fake = fixture
    def mutate(**kwargs):
        report = fake(**kwargs)
        (kwargs['output']/'lib/main.dart').write_text('changed')
        return report
    monkeypatch.setattr(managed, 'assemble', mutate)
    with pytest.raises(DeploymentError, match='staging changed'):
        run(root)
    assert not (root/'lib/domain/item.dart').exists()


def test_existing_lock_refused(fixture):
    root, _ = fixture
    (root/'.cidd/deployment.lock').write_text('other process')
    with pytest.raises(DeploymentError, match='lock exists'):
        run(root)
    assert (root/'.cidd/deployment.lock').read_text() == 'other process'
