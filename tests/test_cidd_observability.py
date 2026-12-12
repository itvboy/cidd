import hashlib
import io
import json
import time
from unittest.mock import patch
import pytest
from cidd.cli import main
from cidd.engine.progress import contract_progress
from cidd.engine.generation import generate_graph
from cidd.engine.selective import selective_generate
from cidd.engine.retry_policy import RetryPolicy
from cidd.providers.base import LLMProvider, LLMResponse


class Terminal(io.StringIO):
    def isatty(self):
        return True


def test_interactive_progress_ticks_and_cleans():
    stream = Terminal()
    with contract_progress(1, 13, 'domain.Ride', stream=stream, interval=.005):
        deadline = time.monotonic() + 1
        while stream.getvalue().count('GENERATING') < 2 and time.monotonic() < deadline:
            time.sleep(.005)
    text = stream.getvalue()
    assert text.count('GENERATING') >= 2
    assert text.endswith('\r') and '\n' not in text
    before = stream.getvalue()
    time.sleep(.02)
    assert stream.getvalue() == before


def test_redirected_progress_is_plain_and_shows_retry():
    stream = io.StringIO()
    with contract_progress(2, 13, 'domain.Ride', attempt=2, stream=stream):
        pass
    assert stream.getvalue() == '[02/13] RETRYING (attempt 2) domain.Ride\n'


def test_interrupt_cleans_line():
    stream = Terminal()
    with pytest.raises(KeyboardInterrupt):
        with contract_progress(1, 1, 'domain.Ride', stream=stream):
            raise KeyboardInterrupt
    assert stream.getvalue().endswith('\r')


def graph(tmp_path):
    contracts = [{'id':'domain.Ride','language':'python','specification':'Implement Ride','skill':'Python','dependencies':[]}]
    payload = json.dumps(contracts, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    path = tmp_path / 'graph.json'
    path.write_text(json.dumps({'schema':'cidd.contract-graph/0.1','contracts':contracts,'fingerprint':hashlib.sha256(payload.encode()).hexdigest()}))
    return path


class Provider(LLMProvider):
    def __init__(self, content='class Ride: pass'):
        self.content = content
    def generate(self, system_prompt, user_prompt):
        return LLMResponse(self.content, 10, 5)


def test_full_and_selective_progress(tmp_path, capsys):
    path = graph(tmp_path)
    first = generate_graph(path, tmp_path/'runs', Provider())
    text = capsys.readouterr().out
    assert 'GENERATING domain.Ride' in text and 'GENERATED' in text and 'tokens |' in text
    from pathlib import Path
    reused = selective_generate(path, Path(first['run_dir']), tmp_path/'reuse', Provider())
    text = capsys.readouterr().out
    assert 'REUSED' in text and 'GENERATING' not in text
    assert reused['results'][0]['source_sha256'] == first['results'][0]['source_sha256']
    second = selective_generate(path, Path(first['run_dir']), tmp_path/'forced', Provider(), force_contracts={'domain.Ride'})
    assert 'GENERATING domain.Ride' in capsys.readouterr().out
    assert second['results'][0]['status'] == 'GENERATED'


@pytest.mark.parametrize('selective',[False, True])
def test_retry_progress(tmp_path, capsys, selective):
    from pathlib import Path
    path = graph(tmp_path)
    options = dict(retry_policy=RetryPolicy(), attempt_provider=lambda settings: Provider('```bad```' if settings.number == 1 else 'class Ride: pass'))
    if selective:
        baseline = generate_graph(path, tmp_path/'baseline', Provider())
        capsys.readouterr()
        result = selective_generate(path, Path(baseline['run_dir']), tmp_path/'run', Provider(), force_contracts={'domain.Ride'}, **options)
    else:
        result = generate_graph(path, tmp_path/'run', Provider(), **options)
    assert result['results'][0]['status'] == 'GENERATED'
    assert 'RETRYING (attempt 2)' in capsys.readouterr().out


def test_missing_graph_prevents_warmup(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.argv', ['cidd','generate','--force','--warmup','--graph',str(tmp_path/'absent.json')])
    with patch('cidd.providers.ollama.urlopen') as call, pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    call.assert_not_called()


def test_cli_metadata(tmp_path, monkeypatch):
    path = graph(tmp_path)
    monkeypatch.setattr('sys.argv',['cidd','generate','--force','--graph',str(path),'--output',str(tmp_path/'runs'),'--model','qwen4','--timeout','600'])
    payload = {'message':{'content':'class Ride: pass'},'prompt_eval_count':10,'eval_count':5}
    with patch('cidd.providers.ollama.urlopen',return_value=io.BytesIO(json.dumps(payload).encode())):
        main()
    manifest = json.loads(next((tmp_path/'runs').glob('*/manifest.json')).read_text())
    assert manifest['model'] == 'qwen4' and manifest['provider'] == 'ollama'
    assert manifest['generation_configuration']['timeout'] == 600
    assert manifest['generation_configuration']['num_ctx'] == 32768
