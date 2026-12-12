from pathlib import Path
from cidd.engine.generation import generate_graph
from cidd.engine.retry_policy import RetryPolicy
from cidd.providers.base import LLMProvider, LLMResponse, LLMProviderError
import pytest
from cidd.contracts.materializer import build_graph, write_graph

@pytest.fixture
def graph_file(tmp_path):
    genome={"genome":"0.1","project":{"name":"todo","template":"flutter","language":"dart"},
            "domain":{"entities":[{"name":"Todo","fields":[{"name":"id","type":"int"}]}]},
            "application":{"use_cases":[]},"infrastructure":{"persistence":[]},"presentation":{"framework":"flutter","screens":[]}}
    path=tmp_path/'graph.json'
    write_graph(build_graph(genome),path)
    return path



class ScriptedProvider(LLMProvider):
    def __init__(self, response, calls, settings):
        self.response, self.calls, self.settings = response, calls, settings
    def generate(self, system_prompt, user_prompt):
        self.calls.append((self.settings, user_prompt))
        if isinstance(self.response, Exception):
            raise self.response
        return LLMResponse(self.response, input_tokens=10, output_tokens=5)

def run(graph_file, tmp_path, responses, policy=RetryPolicy()):
    calls = []
    def factory(settings):
        return ScriptedProvider(responses[settings.number-1], calls, settings)
    result = generate_graph(graph_file, tmp_path/'runs', factory(policy.first_attempt()), retry_policy=policy, attempt_provider=factory)
    return result, calls

def test_retry_recovers_without_prior_source(graph_file, tmp_path):
    result, calls = run(graph_file, tmp_path, ['```bad SECRET_PREVIOUS_SOURCE', 'class Todo {}'])
    entry = result['results'][0]
    assert entry['status'] == 'GENERATED'
    assert [s.think for s, _ in calls] == [False, True]
    assert 'VALIDATION FEEDBACK:' in calls[1][1]
    assert 'SECRET_PREVIOUS_SOURCE' not in calls[1][1]
    assert calls[1][1].startswith(calls[0][1])
    assert result['input_tokens'] == 20 and result['output_tokens'] == 10
    assert len(entry['attempts']) == 2
    assert (Path(result['run_dir']) / entry['attempts'][0]['raw_response_path']).read_text() == '```bad SECRET_PREVIOUS_SOURCE'

def test_success_does_not_retry(graph_file, tmp_path):
    result, calls = run(graph_file, tmp_path, ['class Todo {}'])
    assert result['results'][0]['status'] == 'GENERATED'
    assert len(calls) == 1

def test_exhausted_retry(graph_file, tmp_path):
    result, calls = run(graph_file, tmp_path, ['', ''])
    assert result['results'][0]['status'] == 'FAILED'
    assert len(calls) == 2

def test_provider_error_not_retried(graph_file, tmp_path):
    result, calls = run(graph_file, tmp_path, [LLMProviderError('offline')])
    assert result['results'][0]['status'] == 'FAILED'
    assert len(calls) == 1

def test_policy_one_attempt(graph_file, tmp_path):
    result, calls = run(graph_file, tmp_path, [''], RetryPolicy(max_attempts=1))
    assert result['results'][0]['status'] == 'FAILED'
    assert len(calls) == 1


def test_attempt_metrics_in_manifest(graph_file, tmp_path):
    import json
    result, _ = run(graph_file, tmp_path, ['', 'class Todo {}'])
    report = result['attempt_metrics']
    assert report['attempt_count'] == 2
    assert report['recovered_contracts'] == 1
    assert result['results'][0]['attempts'][0]['failure_kind'] == 'validation'
    assert result['results'][0]['attempts'][1]['failure_kind'] is None
    assert json.loads((Path(result['run_dir']) / 'manifest.json').read_text())['attempt_metrics'] == report
