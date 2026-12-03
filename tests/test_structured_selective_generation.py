import hashlib
import json
from pathlib import Path

from cidd.contracts.materializer import build_graph, write_graph
from cidd.engine.generation import generate_graph
from cidd.engine.selective import selective_generate
from cidd.providers.base import LLMProvider, LLMResponse


class RecordingStructuredProvider(LLMProvider):
    def __init__(self, *, revision=1, invalid=False):
        self.calls = []
        self.responses = {}
        self.revision = revision
        self.invalid = invalid

    def generate(self, system_prompt, user_prompt):
        assert "OUTPUT PROTOCOL" in system_prompt

        contract_id = (
            user_prompt.splitlines()[0]
            .removeprefix("CONTRACT ID: ")
        )

        self.calls.append(contract_id)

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

def test_selective_structured_regeneration(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    original_files = snapshot_files(baseline)

    provider = RecordingStructuredProvider(revision=2)

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        force_contracts={"domain.Todo"},
    )

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    assert provider.calls == ["domain.Todo"]

    todo = entries["domain.Todo"]
    category = entries["domain.Category"]

    assert todo["status"] == "GENERATED"
    assert todo["decision"] == "FORCED"

    assert category["status"] == "REUSED"
    assert category["decision"] == "UNCHANGED"

    run_dir = Path(report["run_dir"])

    original_category = (
        baseline / "domain" / "Category.dart"
    ).read_bytes()

    reused_category = (
        run_dir / category["path"]
    ).read_bytes()

    assert reused_category == original_category

    assert category["source_sha256"] == (
        hashlib.sha256(original_category).hexdigest()
    )

    regenerated_todo = (
        run_dir / todo["path"]
    ).read_text(encoding="utf-8")

    assert "revision = 2" in regenerated_todo

    raw_path = run_dir / todo["raw_response_path"]

    assert raw_path.read_bytes() == (
        provider.responses["domain.Todo"].encode("utf-8")
    )

    assert "raw_response_path" not in category

    assert category["input_tokens"] == 0
    assert category["output_tokens"] == 0

    assert report["input_tokens"] == 42
    assert report["output_tokens"] == 30

    assert snapshot_files(baseline) == original_files

def test_selective_preserves_invalid_response(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    original_files = snapshot_files(baseline)

    provider = RecordingStructuredProvider(invalid=True)

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        force_contracts={"domain.Todo"},
    )

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    assert provider.calls == ["domain.Todo"]

    todo = entries["domain.Todo"]
    category = entries["domain.Category"]

    assert todo["status"] == "FAILED"
    assert todo["decision"] == "FORCED"
    assert "error" in todo

    assert category["status"] == "REUSED"

    assert todo["input_tokens"] == 42
    assert todo["output_tokens"] == 30

    assert report["input_tokens"] == 42
    assert report["output_tokens"] == 30

    run_dir = Path(report["run_dir"])

    raw_path = run_dir / todo["raw_response_path"]

    assert raw_path.read_bytes() == (
        provider.responses["domain.Todo"].encode("utf-8")
    )

    assert not (
        run_dir / "domain" / "Todo.dart"
    ).exists()

    assert snapshot_files(baseline) == original_files

def test_generation_records_source_hashes(tmp_path):
    _, baseline = make_baseline(tmp_path)

    manifest = json.loads(
        (baseline / "manifest.json").read_text(
            encoding="utf-8"
        )
    )

    for entry in manifest["results"]:
        source = baseline / entry["path"]

        assert entry["source_sha256"] == (
            hashlib.sha256(source.read_bytes()).hexdigest()
        )

def test_selective_rejects_modified_source(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    source = baseline / "domain" / "Todo.dart"

    source.write_bytes(
        source.read_bytes() + b"\n// Unauthorized change\n"
    )

    provider = RecordingStructuredProvider()

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
    )

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    todo = entries["domain.Todo"]

    assert todo["status"] == "FAILED"
    assert "Previous source modified" in todo["error"]

    assert entries["domain.Category"]["status"] == "REUSED"

    assert provider.calls == []

    assert not (
        Path(report["run_dir"]) / "domain" / "Todo.dart"
    ).exists()

def test_selective_rejects_missing_source_hash(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    manifest_path = baseline / "manifest.json"

    manifest = json.loads(
        manifest_path.read_text(encoding="utf-8")
    )

    for entry in manifest["results"]:
        if entry["id"] == "domain.Todo":
            entry.pop("source_sha256")

    manifest_path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    provider = RecordingStructuredProvider()

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
    )

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    todo = entries["domain.Todo"]

    assert todo["status"] == "FAILED"
    assert "Previous source hash missing" in todo["error"]

    assert entries["domain.Category"]["status"] == "REUSED"

    assert provider.calls == []
