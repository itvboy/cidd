"""Managed project deployment acceptance tests."""

import json

import pytest

from cidd.engine.deployment import (
    DeploymentError,
    deploy,
)


def write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def make_assembly(tmp_path):
    project = tmp_path / "project"
    staging = project / ".cidd" / "staging"

    project.mkdir()
    staging.mkdir(parents=True)

    relative = "lib/domain/nearby_vendor.dart"

    write(staging, relative, "class NearbyVendor {}")

    report = {
        "schema": "cidd.assembly-report/0.1",
        "graph_fingerprint": "test-fingerprint",
        "package": "test_app",
        "contracts": [
            {
                "id": "domain.NearbyVendor",
                "status": "ASSEMBLED",
                "path": relative,
            }
        ],
        "bootstrap": {"status": "PASS"},
        "pub_get": {"status": "PASS"},
        "analyzer": {"status": "PASS"},
        "dependencies_added": [],
    }

    write(
        staging,
        "cidd-assembly-report.json",
        json.dumps(report),
    )

    return project, staging, report, relative


def test_initial_deployment(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    deploy(
        project=project,
        staging=staging,
        report=report,
    )

    assert (project / relative).read_text(
        encoding="utf-8"
    ) == "class NearbyVendor {}"

    assert (
        project / ".cidd/deployment-manifest.json"
    ).is_file()


def test_failed_assembly_rejected(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    report["analyzer"]["status"] = "FAIL"

    with pytest.raises(DeploymentError):
        deploy(
            project=project,
            staging=staging,
            report=report,
        )

    assert not (project / relative).exists()


def test_unvalidated_assembly_rejected(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    report["analyzer"]["status"] = "NOT_RUN"

    with pytest.raises(DeploymentError):
        deploy(
            project=project,
            staging=staging,
            report=report,
        )

    assert not (project / relative).exists()


def test_preserve_user_files(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    custom = write(
        project,
        "lib/domain/custom_entity.dart",
        "class CustomEntity {}",
    )

    deploy(
        project=project,
        staging=staging,
        report=report,
    )

    assert custom.read_text(
        encoding="utf-8"
    ) == "class CustomEntity {}"

    assert (project / relative).is_file()


def test_update_managed_files(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    deploy(project=project, staging=staging, report=report)

    updated = "class NearbyVendor { final int id = 1; }"

    write(staging, relative, updated)

    deploy(project=project, staging=staging, report=report)

    assert (project / relative).read_text(
        encoding="utf-8"
    ) == updated


def test_modified_file_conflict(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    deploy(project=project, staging=staging, report=report)

    human_code = "class NearbyVendor { /* Human modification */ }"

    write(project, relative, human_code)

    write(staging, relative, "class NearbyVendor { int id = 2; }")

    with pytest.raises(DeploymentError, match="Modified managed file"):
        deploy(project=project, staging=staging, report=report)

    assert (project / relative).read_text(
        encoding="utf-8"
    ) == human_code


def test_unmanaged_file_conflict(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    human_code = "class NearbyVendor { /* Developer owned */ }"

    write(project, relative, human_code)

    with pytest.raises(DeploymentError, match="Unmanaged file conflict"):
        deploy(project=project, staging=staging, report=report)

    assert (project / relative).read_text(
        encoding="utf-8"
    ) == human_code


def test_deployment_backup(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    deploy(project=project, staging=staging, report=report)

    original = (project / relative).read_bytes()

    write(staging, relative, "class NearbyVendor { int id = 3; }")

    deploy(project=project, staging=staging, report=report)

    backup = project / ".cidd" / "rollback" / relative

    assert backup.read_bytes() == original


def test_deployment_manifest_hash(tmp_path):
    import hashlib

    project, staging, report, relative = make_assembly(tmp_path)

    deploy(project=project, staging=staging, report=report)

    manifest = json.loads(
        (project / ".cidd/deployment-manifest.json").read_text(
            encoding="utf-8"
        )
    )

    expected_hash = hashlib.sha256(
        (project / relative).read_bytes()
    ).hexdigest()

    assert manifest["schema"] == "cidd.deployment/0.1"
    assert manifest["graph_fingerprint"] == report["graph_fingerprint"]
    assert manifest["files"][relative]["sha256"] == expected_hash

    assert (
        manifest["files"][relative]["contract_id"]
        == "domain.NearbyVendor"
    )


def test_path_traversal_rejected(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    report["contracts"][0]["path"] = "lib/../../escaped.dart"

    with pytest.raises(DeploymentError):
        deploy(project=project, staging=staging, report=report)

    assert not (tmp_path / "escaped.dart").exists()
    assert not (project / relative).exists()


def test_conflict_prevents_partial_deployment(tmp_path):
    project, staging, report, relative = make_assembly(tmp_path)

    second = "lib/domain/second_entity.dart"

    write(staging, second, "class SecondEntity {}")
    write(project, second, "class SecondEntity { /* Human */ }")

    report["contracts"].append({
        "id": "domain.SecondEntity",
        "status": "ASSEMBLED",
        "path": second,
    })

    with pytest.raises(DeploymentError):
        deploy(project=project, staging=staging, report=report)

    assert not (project / relative).exists()

    assert (project / second).read_text(
        encoding="utf-8"
    ) == "class SecondEntity { /* Human */ }"


def test_failed_deployment_restores_files(tmp_path, monkeypatch):
    import cidd.engine.deployment as deployment

    project, staging, report, relative = make_assembly(tmp_path)

    deploy(project=project, staging=staging, report=report)

    original = (project / relative).read_bytes()

    manifest_path = project / ".cidd/deployment-manifest.json"
    original_manifest = manifest_path.read_bytes()

    write(staging, relative, "class NearbyVendor { int id = 4; }")

    second = "lib/domain/second_entity.dart"

    write(staging, second, "class SecondEntity {}")

    report["contracts"].append({
        "id": "domain.SecondEntity",
        "status": "ASSEMBLED",
        "path": second,
    })

    original_writer = deployment._atomic_write

    def failing_writer(path, content):
        if path == project / second:
            raise OSError("Simulated deployment failure")

        return original_writer(path, content)

    monkeypatch.setattr(
        deployment,
        "_atomic_write",
        failing_writer,
    )

    with pytest.raises(DeploymentError):
        deploy(project=project, staging=staging, report=report)

    assert (project / relative).read_bytes() == original
    assert not (project / second).exists()
    assert manifest_path.read_bytes() == original_manifest
