import json
from unittest.mock import patch
import pytest
from cidd import cli
from cidd.workers.response_schema import WORKER_RESPONSE_SCHEMA


@pytest.mark.parametrize('selective', [False, True])
@pytest.mark.parametrize('enabled', [False, True])
def test_cli_routes_retry_options(tmp_path, monkeypatch, capsys, selective, enabled):
    run = tmp_path / 'run'
    run.mkdir()
    (run / 'manifest.json').write_text(json.dumps({'attempt_metrics': {
        'attempt_count': 2, 'first_attempt_successes': 0,
        'recovered_contracts': 1, 'retried_contracts': 1}}))
    report = {'run_dir': str(run), 'input_tokens': 1, 'output_tokens': 2,
              'results': [{'status': 'GENERATED'}]}
    argv = ['cidd', 'generate', '--model', 'qwen4', '--structured']
    argv += ['--reuse-run', str(tmp_path / 'baseline')] if selective else ['--force']
    if enabled:
        argv.append('--auto-retry')
    monkeypatch.setattr('sys.argv', argv)
    target = 'selective_generate' if selective else 'generate_graph'
    with patch('cidd.cli.create_provider') as factory, patch('cidd.cli.' + target, return_value=report) as engine:
        cli.main()
        kwargs = engine.call_args.kwargs
        if enabled:
            policy = kwargs['retry_policy']
            from cidd.engine.retry_policy import FailureKind
            first = policy.first_attempt()
            second = policy.after_failure(1, FailureKind.VALIDATION)
            kwargs['attempt_provider'](first)
            kwargs['attempt_provider'](second)
            assert factory.call_args_list[-2].kwargs == dict(provider='ollama', model='qwen4', think=False, response_schema=WORKER_RESPONSE_SCHEMA)
            assert factory.call_args_list[-1].kwargs == dict(provider='ollama', model='qwen4', think=True, response_schema=WORKER_RESPONSE_SCHEMA)
            assert 'Recovered: 1/1' in capsys.readouterr().out
        else:
            assert 'retry_policy' not in kwargs
            assert 'attempt_provider' not in kwargs
            assert factory.call_count == 1


@pytest.mark.parametrize('extra', [[], ['--provider', 'meta', '--structured'], ['--structured', '--snapshot', 'baseline']])
def test_cli_rejects_unsupported_retry_modes(monkeypatch, extra):
    monkeypatch.setattr('sys.argv', ['cidd', 'generate', '--auto-retry', *extra])
    with patch('cidd.engine.snapshot_selector.select_active_snapshot', return_value=None), patch('cidd.cli.create_provider') as factory:
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        factory.assert_not_called()
