import json
from pathlib import Path

from cidd.contracts.materializer import build_graph, write_graph
from cidd.engine.generation import generate_graph
from cidd.providers.base import LLMProvider, LLMResponse


class StructuredDummyProvider(LLMProvider):
    def generate(self, system_prompt, user_prompt):
        assert "OUTPUT PROTOCOL" in system_prompt

        return LLMResponse(
            content=json.dumps({
                "schema": "cidd.worker-response/0.2",
                "contract_id": "domain.Todo",
                "status": "completed",
                "imports": [],
                "dependencies": [],
                "code": "class Todo {}",
                "issues": [],
                "comments": [],
            }),
            input_tokens=42,
            output_tokens=30,
        )


def test_structured_generation_writes_dart(tmp_path):
    genome = {
        "genome": "0.1",
        "project": {
            "name": "todo",
            "template": "flutter",
            "language": "dart",
        },
        "domain": {
            "entities": [{
                "name": "Todo",
                "fields": [{
                    "name": "id",
                    "type": "int",
                }],
            }],
        },
        "application": {"use_cases": []},
        "infrastructure": {"persistence": []},
        "presentation": {
            "framework": "flutter",
            "screens": [],
        },
    }

    graph_path = tmp_path / "graph.json"
    write_graph(build_graph(genome), graph_path)

    report = generate_graph(
        graph_path,
        tmp_path / "runs",
        StructuredDummyProvider(),
        structured=True,
    )

    assert report["results"][0]["status"] == "GENERATED"

    source = (
        Path(report["run_dir"]) / "domain" / "Todo.dart"
    ).read_text(encoding="utf-8")

    assert source.strip() == "class Todo {}"
    assert '"schema"' not in source
    assert report["input_tokens"] == 42
    assert report["output_tokens"] == 30

    entry = report["results"][0]

    assert entry["raw_response_path"] == (
        "responses/domain.Todo.raw.txt"
    )

    raw_path = Path(report["run_dir"]) / entry["raw_response_path"]

    assert raw_path.is_file()

    raw_response = json.loads(
        raw_path.read_text(encoding="utf-8")
    )

    assert raw_response["schema"] == "cidd.worker-response/0.2"
    assert raw_response["contract_id"] == "domain.Todo"
    assert raw_response["code"] == "class Todo {}"


class InvalidStructuredProvider(LLMProvider):
    RAW_RESPONSE = '{"schema": "cidd.worker-response/0.2",\r\n'

    def generate(self, system_prompt, user_prompt):
        return LLMResponse(
            content=self.RAW_RESPONSE,
            input_tokens=42,
            output_tokens=15,
        )

def test_preserves_invalid_structured_response(tmp_path):
    genome = {
        "genome": "0.1",
        "project": {
            "name": "todo",
            "template": "flutter",
            "language": "dart",
        },
        "domain": {
            "entities": [{
                "name": "Todo",
                "fields": [{
                    "name": "id",
                    "type": "int",
                }],
            }],
        },
        "application": {"use_cases": []},
        "infrastructure": {"persistence": []},
        "presentation": {
            "framework": "flutter",
            "screens": [],
        },
    }

    graph_path = tmp_path / "graph.json"
    write_graph(build_graph(genome), graph_path)

    report = generate_graph(
        graph_path,
        tmp_path / "runs",
        InvalidStructuredProvider(),
        structured=True,
    )

    entry = report["results"][0]

    assert entry["status"] == "FAILED"
    assert "error" in entry

    assert entry["input_tokens"] == 42
    assert entry["output_tokens"] == 15

    assert report["input_tokens"] == 42
    assert report["output_tokens"] == 15

    raw_path = (
        Path(report["run_dir"])
        / entry["raw_response_path"]
    )

    assert raw_path.is_file()

    assert raw_path.read_bytes() == (
        InvalidStructuredProvider.RAW_RESPONSE.encode("utf-8")
    )

    source_path = (
        Path(report["run_dir"])
        / "domain"
        / "Todo.dart"
    )

    assert not source_path.exists()
