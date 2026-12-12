import io
import json
from unittest.mock import patch
from urllib.error import URLError
import pytest
from cidd.providers.ollama import OllamaProvider
from cidd.providers.base import LLMProviderError
from cidd.cli import main, positive_seconds


def test_warmup_and_generation_use_independent_timeouts_and_same_context():
    requests = []
    def fake(request, timeout):
        requests.append((request.full_url, json.loads(request.data), timeout))
        result = {"done": True} if request.full_url.endswith('/generate') else {"message": {"content": "ok"}}
        return io.BytesIO(json.dumps(result).encode())
    p = OllamaProvider(model='qwen4', timeout=600, warmup_timeout=1200, keep_alive='30m', response_schema={'type':'object'})
    with patch('cidd.providers.ollama.urlopen', side_effect=fake):
        assert p.warmup() >= 0
        assert p.generate('system', 'user').content == 'ok'
    warm, chat = requests
    assert warm[0].endswith('/generate') and chat[0].endswith('/chat')
    assert warm[2] == 1200 and chat[2] == 600
    assert warm[1]['options']['num_ctx'] == chat[1]['options']['num_ctx'] == 32768
    assert warm[1]['prompt'] == '' and 'format' not in warm[1]
    assert chat[1]['format'] == {'type':'object'}
    assert warm[1]['keep_alive'] == chat[1]['keep_alive'] == '30m'


@pytest.mark.parametrize('error', [TimeoutError('timed out'), URLError(TimeoutError('timed out'))])
def test_timeout_diagnostic(error):
    with patch('cidd.providers.ollama.urlopen', side_effect=error):
        with pytest.raises(LLMProviderError, match='generate timed out'):
            OllamaProvider().warmup()
        with pytest.raises(LLMProviderError, match='chat timed out'):
            OllamaProvider().generate('s', 'u')


def test_incomplete_warmup_rejected():
    with patch('cidd.providers.ollama.urlopen', return_value=io.BytesIO(b'{"done":false}')):
        with pytest.raises(LLMProviderError, match='did not complete'):
            OllamaProvider().warmup()


@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf', 'abc'])
def test_invalid_cli_timeout(value):
    import argparse
    with pytest.raises(argparse.ArgumentTypeError):
        positive_seconds(value)


def test_cli_warmup_failure_stops_generation(monkeypatch):
    monkeypatch.setattr('sys.argv', ['cidd','generate','--force','--warmup','--timeout','600'])
    with patch('cidd.cli.load_verified_graph', return_value=(object(),)), patch('cidd.providers.ollama.urlopen', side_effect=TimeoutError()), patch('cidd.cli.generate_graph') as generate:
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 1
        generate.assert_not_called()


def test_cli_propagates_timeout_to_retry(tmp_path, monkeypatch):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text('{}')
    monkeypatch.setattr('sys.argv', ['cidd','generate','--force','--structured','--auto-retry','--warmup','--timeout','600','--warmup-timeout','1200'])
    def fake_generate(*args, **kwargs):
        from cidd.engine.retry_policy import AttemptSettings
        retry = kwargs['attempt_provider'](AttemptSettings(number=2, think=True, include_feedback=True))
        assert retry.timeout == 600 and retry.warmup_timeout == 1200 and retry.keep_alive == '30m'
        return {'run_dir': str(tmp_path), 'input_tokens': 0, 'output_tokens': 0, 'results': []}
    with patch('cidd.cli.load_verified_graph', return_value=(object(),)), patch('cidd.providers.ollama.urlopen', return_value=io.BytesIO(b'{"done":true}')), patch('cidd.cli.generate_graph', side_effect=fake_generate):
        main()
    assert json.loads(manifest.read_text())['model_warmup_seconds'] >= 0
