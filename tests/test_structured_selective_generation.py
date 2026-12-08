import hashlib
import json
from pathlib import Path

from cidd.contracts.materializer import build_graph, write_graph
from cidd.engine.generation import generate_graph
from cidd.engine.selective import selective_generate
from cidd.providers.base import LLMProvider, LLMResponse
import pytest

from cidd.engine.generation import GenerationError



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


def test_full_generation_with_explicit_package(tmp_path):
    graph_path = make_graph(tmp_path)

    # Simulate a graph located outside a Flutter project.
    (tmp_path / "pubspec.yaml").unlink()

    provider = RecordingStructuredProvider()

    report = generate_graph(
        graph_path,
        tmp_path / "baseline",
        provider,
        structured=True,
        package_name="taxicat_mobile",
    )

    assert report["package_name"] == "taxicat_mobile"

    assert all(
        entry["status"] == "GENERATED"
        for entry in report["results"]
    )

    manifest = json.loads(
        (Path(report["run_dir"]) / "manifest.json")
        .read_text(encoding="utf-8")
    )

    assert manifest["package_name"] == "taxicat_mobile"

    assert len(provider.calls) == 2


def test_selective_with_explicit_package(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    original_files = snapshot_files(baseline)

    (tmp_path / "pubspec.yaml").unlink()

    provider = RecordingStructuredProvider(revision=2)

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        force_contracts={"domain.Todo"},
        package_name="selective_test",
    )

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    assert report["package_name"] == "selective_test"

    assert provider.calls == ["domain.Todo"]

    assert entries["domain.Todo"]["status"] == "GENERATED"
    assert entries["domain.Category"]["status"] == "REUSED"

    assert entries["domain.Category"]["input_tokens"] == 0
    assert entries["domain.Category"]["output_tokens"] == 0

    run_dir = Path(report["run_dir"])

    original = baseline / "domain" / "Category.dart"
    reused = run_dir / entries["domain.Category"]["path"]

    assert original.read_bytes() == reused.read_bytes()

    assert snapshot_files(baseline) == original_files

    manifest = json.loads(
        (run_dir / "manifest.json")
        .read_text(encoding="utf-8")
    )

    assert manifest["package_name"] == "selective_test"


def test_selective_rejects_incompatible_package(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    original_files = snapshot_files(baseline)

    provider = RecordingStructuredProvider()

    output = tmp_path / "selective"

    with pytest.raises(
        GenerationError,
        match="Dart package mismatch",
    ):
        selective_generate(
            graph_path,
            baseline,
            output,
            provider,
            structured=True,
            package_name="radar_botanero",
        )

    assert provider.calls == []

    assert not output.exists()

    assert snapshot_files(baseline) == original_files


def test_selective_inherits_package_from_manifest(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    (tmp_path / "pubspec.yaml").unlink()

    provider = RecordingStructuredProvider(revision=2)

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        force_contracts={"domain.Todo"},
    )

    assert report["package_name"] == "selective_test"

    assert provider.calls == ["domain.Todo"]

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    assert entries["domain.Category"]["status"] == "REUSED"
    assert entries["domain.Todo"]["status"] == "GENERATED"


def test_selective_accepts_legacy_manifest(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    manifest_path = baseline / "manifest.json"

    manifest = json.loads(
        manifest_path.read_text(encoding="utf-8")
    )

    # Simulate a run created before package metadata existed.
    manifest.pop("package_name")

    manifest_path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    (tmp_path / "pubspec.yaml").unlink()

    original_files = snapshot_files(baseline)

    provider = RecordingStructuredProvider(revision=2)

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        force_contracts={"domain.Todo"},
        package_name="selective_test",
    )

    assert report["package_name"] == "selective_test"

    assert provider.calls == ["domain.Todo"]

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    assert entries["domain.Category"]["status"] == "REUSED"
    assert entries["domain.Todo"]["status"] == "GENERATED"

    original = baseline / "domain" / "Category.dart"

    reused = (
        Path(report["run_dir"])
        / entries["domain.Category"]["path"]
    )

    assert original.read_bytes() == reused.read_bytes()

    assert snapshot_files(baseline) == original_files


def test_selective_rejects_invalid_package(tmp_path):
    graph_path, baseline = make_baseline(tmp_path)

    provider = RecordingStructuredProvider()

    output = tmp_path / "selective"

    with pytest.raises(
        GenerationError,
        match="Invalid Dart package name",
    ):
        selective_generate(
            graph_path,
            baseline,
            output,
            provider,
            structured=True,
            package_name="Invalid-Package",
        )

    assert provider.calls == []

    assert not output.exists()


@pytest.mark.parametrize(
    "import_package",
    ["selective_test", "foreign_package"],
)
def test_legacy_manifest_import_compatibility(
    tmp_path,
    import_package,
):    
    graph_path, baseline = make_baseline(tmp_path)

    manifest_path = baseline / "manifest.json"

    manifest = json.loads(
        manifest_path.read_text(encoding="utf-8")
    )

    # Simulate a historical manifest without package identity.
    manifest.pop("package_name", None)

    category_entry = next(
        entry
        for entry in manifest["results"]
        if entry["id"] == "domain.Category"
    )

    source_path = baseline / category_entry["path"]

    # Introduce a package import into the historical source.
    source = (
        f"import 'package:{import_package}/external.dart';\n"
        + source_path.read_text(encoding="utf-8")
    )

    source_path.write_text(source, encoding="utf-8")

    category_entry["source_sha256"] = hashlib.sha256(
        source_path.read_bytes()
    ).hexdigest()

    manifest_path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    # Category has no declared dependencies, so neither
    # import is permitted by the contract isolation policy.
    original_files = snapshot_files(baseline)

    (tmp_path / "pubspec.yaml").unlink()

    provider = RecordingStructuredProvider()

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        package_name="selective_test",
    )

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    # Even a matching package cannot authorize an
    # undeclared dependency.
    assert entries["domain.Category"]["status"] == "FAILED"

    assert "Unknown or undeclared import" in (
        entries["domain.Category"]["error"]
    )

    assert entries["domain.Todo"]["status"] == "REUSED"

    assert provider.calls == []

    assert snapshot_files(baseline) == original_files

@pytest.mark.parametrize(
    "package_name",
    ("taxicat_mobile", "radar_botanero"),
)
def test_full_generation_propagates_package_to_worker(
    tmp_path,
    package_name,
):
    graph_path = make_graph(tmp_path)

    # Require explicit package resolution.
    (tmp_path / "pubspec.yaml").unlink()

    provider = RecordingStructuredProvider()

    report = generate_graph(
        graph_path,
        tmp_path / "baseline",
        provider,
        structured=True,
        package_name=package_name,
    )

    assert report["package_name"] == package_name

    assert len(provider.calls) == 2

    assert all(
        entry["status"] == "GENERATED"
        for entry in report["results"]
    )

    for contract_id in provider.calls:
        prompt = provider.prompts[contract_id]["user"]

        assert (
            f"DART PACKAGE NAME: {package_name}"
            in prompt
        )

        assert "DART IMPORT MAPPINGS:" in prompt

        mappings = prompt.split(
            "DART IMPORT MAPPINGS:",
            1,
        )[1].strip()

        assert mappings == "None"


@pytest.mark.parametrize(
    "package_source",
    ("explicit", "pubspec", "manifest"),
)
def test_selective_propagates_package_to_worker(
    tmp_path,
    package_source,
):
    graph_path, baseline = make_baseline(tmp_path)

    original_files = snapshot_files(baseline)

    provider = RecordingStructuredProvider(
        revision=2,
    )

    kwargs = {}

    if package_source == "explicit":
        (tmp_path / "pubspec.yaml").unlink()
        kwargs["package_name"] = "selective_test"

    elif package_source == "manifest":
        (tmp_path / "pubspec.yaml").unlink()

    report = selective_generate(
        graph_path,
        baseline,
        tmp_path / "selective",
        provider,
        structured=True,
        force_contracts={"domain.Todo"},
        **kwargs,
    )

    assert report["package_name"] == "selective_test"

    assert provider.calls == ["domain.Todo"]

    prompt = provider.prompts["domain.Todo"]["user"]

    assert "DART PACKAGE NAME: selective_test" in prompt
    assert "DART IMPORT MAPPINGS:" in prompt

    entries = {
        entry["id"]: entry
        for entry in report["results"]
    }

    assert entries["domain.Todo"]["status"] == "GENERATED"
    assert entries["domain.Category"]["status"] == "REUSED"

    assert "domain.Category" not in provider.prompts

    assert entries["domain.Category"]["input_tokens"] == 0
    assert entries["domain.Category"]["output_tokens"] == 0

    # The baseline must remain completely unchanged.
    assert snapshot_files(baseline) == original_files
