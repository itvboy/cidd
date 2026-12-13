"""Assembly preservation tests for hybrid development."""

import json
import pytest

from cidd.engine.assembly import assemble


def write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def assembly_project(tmp_path):
    project = tmp_path / "project"
    run = tmp_path / "run"
    output = tmp_path / "assembled"

    write(project, "pubspec.yaml", "name: test_app\n")
    write(run, "domain/NearbyVendor.dart", "class NearbyVendor {}")

    graph = {
        "fingerprint": "test-preservation",
        "contracts": [
            {
                "id": "domain.NearbyVendor",
                "specification": "{}",
                "dependencies": [],
            }
        ],
    }

    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")

    return project, run, output, graph_path


def test_preserve_human_sources(assembly_project):
    project, run, output, graph = assembly_project

    human_files = {
        "lib/domain/custom_entity.dart": "class CustomEntity {}",
        "lib/application/custom_use_case.dart": "class CustomUseCase {}",
        "lib/infrastructure/custom_service.dart": "class CustomService {}",
        "lib/presentation/custom_widget.dart": "class CustomWidget {}",
    }

    for relative, content in human_files.items():
        write(project, relative, content)

    assemble(graph, run, project, output, analyze=False)

    for relative, content in human_files.items():
        assert (output / relative).read_text(encoding="utf-8") == content


def test_update_generated_source(assembly_project):
    project, run, output, graph = assembly_project
    relative = "lib/domain/nearby_vendor.dart"

    write(project, relative, "class NearbyVendor { int oldId = 1; }")

    assemble(graph, run, project, output, analyze=False)

    code = (output / relative).read_text(encoding="utf-8")

    assert "class NearbyVendor {}" in code
    assert "oldId" not in code


def test_preserve_original_project(assembly_project):
    project, run, output, graph = assembly_project
    relative = "lib/domain/nearby_vendor.dart"

    original = "class NearbyVendor { int originalId = 1; }"

    write(project, relative, original)

    assemble(graph, run, project, output, analyze=False)

    assert (project / relative).read_text(encoding="utf-8") == original


def test_preserve_unrelated_resources(assembly_project):
    project, run, output, graph = assembly_project

    resources = {
        "assets/config.json": '{"enabled": true}',
        "android/custom.properties": "custom=true",
        "lib/custom/helper.dart": "class Helper {}",
        "specs/product_spec.md": "# Product",
    }

    for relative, content in resources.items():
        write(project, relative, content)

    assemble(graph, run, project, output, analyze=False)

    for relative, content in resources.items():
        assert (output / relative).read_text(encoding="utf-8") == content
