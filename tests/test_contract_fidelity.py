import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cidd.engine.fidelity import ContractFidelityError, validate_fidelity
from cidd.engine.generation import generate_graph
from cidd.engine.selective import selective_generate
from cidd.engine.retry_policy import RetryPolicy
from cidd.providers.base import LLMProvider, LLMResponse

TITLE = 'CIDD Counter Lab v2'
CID = 'presentation.CounterView'
GOOD = "class CounterView { dynamic build() => AppBar(title: const Text('CIDD Counter Lab v2')); }"
BAD = GOOD.replace(TITLE, 'Counter Lab')


def contract(title=TITLE):
    return SimpleNamespace(language='dart', contract_id=CID, specification=json.dumps({'title': title}))


@pytest.mark.parametrize('source', [GOOD, GOOD.replace("'CIDD Counter Lab v2'", '"CIDD Counter Lab v2"'), GOOD.replace('const Text', 'Text'), GOOD.replace('title:', 'title: /* nested /* comment */ ok */')])
def test_valid_title(source):
    validate_fidelity(contract(), source)


@pytest.mark.parametrize('source', [BAD, 'class CounterView {}', BAD + '\n// '+GOOD, BAD + '\n/* '+GOOD+' */', BAD + '\n/* outer /* nested */ '+GOOD+' */', BAD + '\nfinal other = "'+TITLE+'";', GOOD.replace("'CIDD Counter Lab v2'", 'dynamicTitle'), GOOD.replace("'CIDD Counter Lab v2'", "'CIDD Counter Lab v2' + suffix"), GOOD.replace("'CIDD Counter Lab v2'", "'CIDD Counter Lab $version'"), GOOD.replace('AppBar','OtherWidget')])
def test_invalid_title(source):
    with pytest.raises(ContractFidelityError):
        validate_fidelity(contract(), source)


def test_not_applicable():
    validate_fidelity(contract(None), BAD)
    c = contract()
    c.contract_id = 'domain.Counter'
    validate_fidelity(c, BAD)
    c.contract_id = CID
    c.specification = 'legacy free text'
    validate_fidelity(c, BAD)


def graph(tmp_path):
    rows = [{'id':CID,'language':'dart','specification':json.dumps({'title':TITLE}), 'skill':'Flutter','dependencies':[]}]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    path = tmp_path/'graph.json'
    path.write_text(json.dumps({'schema':'cidd.contract-graph/0.1','contracts':rows,'fingerprint':digest}))
    return path


class Provider(LLMProvider):
    def __init__(self, source, prompts):
        self.source, self.prompts = source, prompts
    def generate(self, system_prompt, user_prompt):
        self.prompts.append(user_prompt)
        return LLMResponse(self.source, 10, 5)


@pytest.mark.parametrize('selective',[False,True])
def test_retry_and_feedback(tmp_path, selective):
    path, prompts = graph(tmp_path), []
    options = dict(package_name='counter_lab', retry_policy=RetryPolicy(), attempt_provider=lambda settings: Provider(BAD if settings.number == 1 else GOOD,prompts))
    if selective:
        baseline = generate_graph(path,tmp_path/'baseline',Provider(GOOD,[]),package_name='counter_lab')
        result = selective_generate(path,Path(baseline['run_dir']),tmp_path/'runs',Provider(BAD,prompts),force_contracts={CID},**options)
    else:
        result = generate_graph(path,tmp_path/'runs',Provider(BAD,prompts),**options)
    entry = result['results'][0]
    assert entry['status'] == 'GENERATED'
    assert entry['attempts'][0]['feedback_code'] == 'contract_fidelity'
    assert entry['attempts'][1]['status'] == 'GENERATED'
    assert 'VALIDATION FEEDBACK:' in prompts[1] and TITLE in prompts[1].split('VALIDATION FEEDBACK:')[-1]


def test_old_invalid_source_regenerates_and_good_source_reuses(tmp_path):
    path, prompts = graph(tmp_path), []
    # Simulate a valid-hash baseline produced before fidelity validation existed.
    with patch('cidd.engine.generation.validate_fidelity'):
        baseline = generate_graph(path,tmp_path/'baseline',Provider(BAD,[]),package_name='counter_lab')
    result = selective_generate(path,Path(baseline['run_dir']),tmp_path/'runs',Provider(GOOD,prompts),package_name='counter_lab')
    entry = result['results'][0]
    assert entry['status'] == 'GENERATED' and entry['decision'] == 'FIDELITY_INVALID'
    assert 'VALIDATION FEEDBACK:' in prompts[0]
    reused = selective_generate(path,Path(result['run_dir']),tmp_path/'reuse',Provider(BAD,prompts),package_name='counter_lab')
    assert reused['results'][0]['status'] == 'REUSED' and len(prompts) == 1


@pytest.mark.parametrize('selective',[False,True])
def test_exhausted_retries_never_stage_invalid_source(tmp_path, selective):
    path = graph(tmp_path)
    options = dict(package_name='counter_lab',retry_policy=RetryPolicy(),attempt_provider=lambda settings: Provider(BAD,[]))
    if selective:
        baseline = generate_graph(path,tmp_path/'baseline',Provider(GOOD,[]),package_name='counter_lab')
        result = selective_generate(path,Path(baseline['run_dir']),tmp_path/'runs',Provider(BAD,[]),force_contracts={CID},**options)
    else:
        result = generate_graph(path,tmp_path/'runs',Provider(BAD,[]),**options)
    entry = result['results'][0]
    assert entry['status'] == 'FAILED' and len(entry['attempts']) == 2
    assert not (Path(result['run_dir'])/'presentation'/'CounterView.dart').exists()
