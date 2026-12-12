from pathlib import Path
import pytest
from cidd.engine.selective import selective_generate
from cidd.engine.generation import GenerationError
from cidd.engine.retry_policy import RetryPolicy
from cidd.providers.base import LLMProviderError
import hashlib
import json
from cidd.contracts.materializer import build_graph, write_graph
from cidd.engine.generation import generate_graph
from cidd.providers.base import LLMProvider, LLMResponse

class RecordingStructuredProvider(LLMProvider):
    def __init__(self, *, revision=1, invalid=False):
        self.calls = []
        self.responses = {}
        self.prompts = {}
        self.revision = revision
        self.invalid = invalid

    def generate(self, system_prompt, user_prompt):
        assert "OUTPUT PROTOCOL" in system_prompt

        contract_id = (
            user_prompt.splitlines()[0]
            .removeprefix("CONTRACT ID: ")
        )

        self.calls.append(contract_id)

        self.prompts[contract_id] = {
            "system": system_prompt,
            "user": user_prompt,
        }

        name = contract_id.split(".", 1)[1]

        if self.invalid:
            content = '{"schema": "cidd.worker-response/0.2",\r\n'
        else:
            content = json.dumps({
                "schema": "cidd.worker-response/0.2",
                "contract_id": contract_id,
                "status": "completed",
                "imports": [],
                "dependencies": [],
                "code": (
                    f"class {name} {{\n"
                    f"  final int revision = {self.revision};\n"
                    "}"
                ),
                "issues": [],
                "comments": [],
            })

        self.responses[contract_id] = content

        return LLMResponse(
            content=content,
            input_tokens=42,
            output_tokens=30,
        )


def make_graph(tmp_path):
    genome = {
        "genome": "0.1",
        "project": {
            "name": "selective_test",
            "template": "flutter",
            "language": "dart",
        },
        "domain": {
            "entities": [
                {
                    "name": "Todo",
                    "fields": [
                        {"name": "id", "type": "int"},
                    ],
                },
                {
                    "name": "Category",
                    "fields": [
                        {"name": "id", "type": "int"},
                    ],
                },
            ],
        },
        "application": {"use_cases": []},
        "infrastructure": {"persistence": []},
        "presentation": {
            "framework": "flutter",
            "screens": [],
        },
    }

    (tmp_path / "pubspec.yaml").write_text(
        "name: selective_test\n",
        encoding="utf-8",
    )

    graph_path = tmp_path / ".cidd" / "graph.json"
    graph_path.parent.mkdir(parents=True)

    write_graph(build_graph(genome), graph_path)

    return graph_path


def make_baseline(tmp_path):
    graph_path = make_graph(tmp_path)

    report = generate_graph(
        graph_path,
        tmp_path / "baseline",
        RecordingStructuredProvider(),
        structured=True,
    )

    assert len(report["results"]) == 2

    assert all(
        entry["status"] == "GENERATED"
        for entry in report["results"]
    )

    return graph_path, Path(report["run_dir"])


def snapshot_files(directory):
    return {
        path.relative_to(directory).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest()
        )
        for path in directory.rglob("*")
        if path.is_file()
    }




@pytest.mark.parametrize('mode', ['recover', 'success', 'exhaust', 'offline', 'reuse'])
def test_selective_retry(tmp_path, mode):
    graph, baseline = make_baseline(tmp_path)
    before = snapshot_files(baseline)
    calls = []
    class Provider(RecordingStructuredProvider):
        def generate(self, system_prompt, user_prompt):
            calls.append((self.settings, user_prompt))
            if mode == 'offline':
                raise LLMProviderError('offline')
            return super().generate(system_prompt, user_prompt)
    def factory(settings):
        p = Provider(revision=2, invalid=mode == 'exhaust' or (mode == 'recover' and settings.number == 1))
        p.settings = settings
        return p
    report = selective_generate(graph, baseline, tmp_path/'selective', RecordingStructuredProvider(),
        structured=True, force_contracts=set() if mode == 'reuse' else {'domain.Todo'},
        retry_policy=RetryPolicy(), attempt_provider=factory)
    entries = {e['id']:e for e in report['results']}
    reused = entries['domain.Category']
    assert reused['status'] == 'REUSED' and 'attempts' not in reused
    assert reused['input_tokens'] == reused['output_tokens'] == 0
    assert snapshot_files(baseline) == before
    assert (Path(report['run_dir'])/reused['path']).read_bytes() == (baseline/reused['path']).read_bytes()
    entry = entries['domain.Todo']
    metrics = report['attempt_metrics']
    assert metrics['attempt_count'] == len(calls)
    assert metrics['recorded_contracts'] == (0 if mode == 'reuse' else 1)
    assert metrics['recovered_contracts'] == (1 if mode == 'recover' else 0)
    if mode == 'offline':
        assert entry['attempts'][0]['failure_kind'] == 'provider'
        assert not metrics['input_tokens_complete']
    if mode == 'reuse':
        assert entry['status'] == 'REUSED' and not calls
        return
    count = 2 if mode in ('recover','exhaust') else 1
    assert len(calls) == len(entry['attempts']) == count
    assert all(prompt.startswith('CONTRACT ID: domain.Todo') for _,prompt in calls)
    assert entry['status'] == ('GENERATED' if mode in ('recover','success') else 'FAILED')
    assert [s.think for s,_ in calls] == ([False,True] if count == 2 else [False])
    if count == 2:
        assert calls[1][1].startswith(calls[0][1])
        assert 'VALIDATION FEEDBACK:' in calls[1][1]
        assert '{"schema": "cidd.worker-response/0.2",' not in calls[1][1][len(calls[0][1]):]
        assert report['input_tokens'] == 84 and report['output_tokens'] == 60
        assert all((Path(report['run_dir'])/a['raw_response_path']).is_file() for a in entry['attempts'])
    if mode in ('exhaust','offline'):
        assert 'path' not in entry
        assert not (Path(report['run_dir'])/'domain/Todo.dart').exists()


def test_retry_configuration_requires_pair(tmp_path):
    graph, baseline = make_baseline(tmp_path)
    with pytest.raises(GenerationError, match='must be supplied together'):
        selective_generate(graph, baseline, tmp_path/'selective', RecordingStructuredProvider(), retry_policy=RetryPolicy())
