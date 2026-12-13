"""Safe deployment of validated CIDD assembly artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile

from pathlib import Path


class DeploymentError(ValueError):
    """Deployment rejected or unsuccessful."""


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (
        hasattr(path, "is_junction")
        and path.is_junction()
    )


def _safe_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise DeploymentError("Invalid artifact path")

    normalized = relative.replace("\\", "/")
    parts = normalized.split("/")

    if (
        normalized.startswith("/")
        or ":" in normalized
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise DeploymentError(
            f"Unsafe artifact path: {relative}"
        )

    current = root

    if _is_link(current):
        raise DeploymentError(f"Linked root: {root}")

    for part in parts:
        current = current / part

        if _is_link(current):
            raise DeploymentError(
                f"Linked artifact path: {current}"
            )

    if not current.resolve().is_relative_to(root.resolve()):
        raise DeploymentError(
            f"Artifact escapes project: {relative}"
        )

    return current


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=".cidd-deploy-",
            delete=False,
        ) as file:
            temporary = Path(file.name)
            file.write(content)

        os.replace(temporary, path)

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _json_bytes(value: dict) -> bytes:
    return (
        json.dumps(value, indent=2, ensure_ascii=False)
        + "\n"
    ).encode("utf-8")


def _validate_report(report: dict) -> None:
    if report.get("schema") != "cidd.assembly-report/0.1":
        raise DeploymentError(
            "Unsupported assembly report"
        )

    for stage in ("bootstrap", "pub_get", "analyzer"):
        if report.get(stage, {}).get("status") != "PASS":
            raise DeploymentError(
                f"Assembly validation failed: {stage}"
            )

    contracts = report.get("contracts")

    if not isinstance(contracts, list) or not contracts:
        raise DeploymentError("No assembled contracts")

    for contract in contracts:
        if contract.get("status") != "ASSEMBLED":
            raise DeploymentError(
                f"Contract not assembled: {contract.get('id')}"
            )


def _read_manifest(path: Path) -> dict:
    if not path.exists():
        return {"files": {}}

    try:
        manifest = json.loads(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as error:
        raise DeploymentError(
            "Invalid deployment manifest"
        ) from error

    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != "cidd.deployment/0.1"
        or not isinstance(manifest.get("files"), dict)
    ):
        raise DeploymentError(
            "Invalid deployment manifest structure"
        )

    return manifest


def deploy(
    *,
    project: Path,
    staging: Path,
    report: dict,
    auxiliary_files: dict[str, str | None] | None = None,
    retired_files: dict[str, str] | None = None,
) -> dict:
    """Publish validated contracts and authorized auxiliary files."""

    project = Path(project).absolute()
    staging = Path(staging).absolute()

    if project.resolve() == staging.resolve():
        raise DeploymentError(
            "Staging and project must be different"
        )

    _validate_report(report)

    manifest_path = _safe_path(
        project,
        ".cidd/deployment-manifest.json",
    )

    previous = _read_manifest(manifest_path)
    previous_files = previous["files"]

    pending = {}
    originals = {}
    managed = dict(previous_files)

    # Preflight: detect every conflict before writing.
    for contract in report["contracts"]:
        relative = contract["path"].replace("\\", "/")

        if not relative.startswith("lib/"):
            raise DeploymentError(
                f"Unsupported contract path: {relative}"
            )

        if not relative.endswith(".dart"):
            raise DeploymentError(
                f"Unsupported contract file: {relative}"
            )

        if relative in pending:
            raise DeploymentError(
                f"Duplicate contract path: {relative}"
            )

        source = _safe_path(staging, relative)
        target = _safe_path(project, relative)

        if not source.is_file():
            raise DeploymentError(
                f"Missing staged artifact: {relative}"
            )

        content = source.read_bytes()

        if target.exists() and not target.is_file():
            raise DeploymentError(
                f"Invalid destination: {relative}"
            )

        original = (
            target.read_bytes()
            if target.exists()
            else None
        )

        owned = previous_files.get(relative)

        if original is not None:
            if owned is None:
                raise DeploymentError(
                    f"Unmanaged file conflict: {relative}"
                )

            if _sha256(original) != owned["sha256"]:
                raise DeploymentError(
                    f"Modified managed file: {relative}"
                )

        pending[relative] = content
        originals[relative] = original

        managed[relative] = {
            "contract_id": contract["id"],
            "sha256": _sha256(content),
        }

    # Auxiliary files require explicit authorization and
    # a matching pre-assembly snapshot.
    allowed_auxiliary = {
        "lib/main.dart": "bootstrap",
        "pubspec.yaml": "configuration",
        "pubspec.lock": "dependency-lock",
    }

    for relative, expected_hash in (auxiliary_files or {}).items():
        if relative not in allowed_auxiliary:
            raise DeploymentError(
                f"Unsupported auxiliary file: {relative}"
            )

        if relative in pending:
            raise DeploymentError(
                f"Duplicate deployment path: {relative}"
            )

        source = _safe_path(staging, relative)
        target = _safe_path(project, relative)

        if not source.is_file():
            raise DeploymentError(
                f"Missing staged auxiliary file: {relative}"
            )

        if target.exists() and not target.is_file():
            raise DeploymentError(
                f"Invalid auxiliary destination: {relative}"
            )

        original = (
            target.read_bytes()
            if target.exists()
            else None
        )

        actual_hash = (
            _sha256(original)
            if original is not None
            else None
        )

        if actual_hash != expected_hash:
            raise DeploymentError(
                f"Auxiliary file changed during assembly: {relative}"
            )

        # Existing managed bootstrap files must remain intact.
        owned = previous_files.get(relative)

        if (
            relative == "lib/main.dart"
            and owned is not None
            and actual_hash != owned["sha256"]
        ):
            raise DeploymentError(
                f"Modified managed bootstrap: {relative}"
            )

        content = source.read_bytes()

        pending[relative] = content
        originals[relative] = original

        managed[relative] = {
            "owner": allowed_auxiliary[relative],
            "sha256": _sha256(content),
        }

    # Retire only explicitly authorized template test files.
    allowed_retirement = {
        "test/widget_test.dart",
        "flutter/test/widget_test.dart",
    }

    retiring = {}

    for relative, expected_hash in (retired_files or {}).items():
        if relative not in allowed_retirement:
            raise DeploymentError(
                f"Unsupported retirement path: {relative}"
            )

        if relative in pending:
            raise DeploymentError(
                f"Conflicting deployment operation: {relative}"
            )

        target = _safe_path(project, relative)
        staged = _safe_path(staging, relative)

        if staged.exists():
            raise DeploymentError(
                f"Retired file still exists in staging: {relative}"
            )

        if not target.is_file():
            raise DeploymentError(
                f"Missing retirement target: {relative}"
            )

        original = target.read_bytes()

        if _sha256(original) != expected_hash:
            raise DeploymentError(
                f"Retirement target modified: {relative}"
            )

        retiring[relative] = original
        originals[relative] = original

        managed.pop(relative, None)

    manifest = {
        "schema": "cidd.deployment/0.1",
        "graph_fingerprint": report.get(
            "graph_fingerprint"
        ),
        "package": report.get("package"),
        "files": managed,
    }

    validated = report.get("validated_artifacts")
    if validated is not None:
        if set(validated) != set(pending):
            raise DeploymentError("Validated artifact set mismatch")
        for relative, content in pending.items():
            if _sha256(content) != validated[relative]:
                raise DeploymentError(f"Staged artifact changed: {relative}")

    # Keep the previous contents for rollback.
    backup_root = _safe_path(
        project,
        ".cidd/rollback",
    )

    backup_files = {}

    for relative, original in originals.items():
        if original is not None:
            backup_path = _safe_path(
                backup_root,
                relative,
            )
            _atomic_write(backup_path, original)

        backup_files[relative] = {
            "existed": original is not None,
            "sha256": (
                _sha256(original)
                if original is not None
                else None
            ),
        }

    old_manifest = (
        manifest_path.read_bytes()
        if manifest_path.exists()
        else None
    )

    if old_manifest is not None:
        _atomic_write(
            _safe_path(
                backup_root,
                "deployment-manifest.json",
            ),
            old_manifest,
        )

    _atomic_write(
        _safe_path(backup_root, "backup.json"),
        _json_bytes({"files": backup_files}),
    )

    # Publish individual files.
    written = []

    try:
        for relative, content in pending.items():
            target = _safe_path(project, relative)

            current = target.read_bytes() if target.is_file() else None
            if current != originals[relative] or (target.exists() and not target.is_file()):
                raise DeploymentError(f"Destination changed: {relative}")
            _atomic_write(target, content)
            written.append(relative)

        for relative, original in retiring.items():
            target = _safe_path(project, relative)

            if (
                not target.is_file()
                or target.read_bytes() != original
            ):
                raise DeploymentError(
                    f"Retirement target changed: {relative}"
                )

            target.unlink()
            written.append(relative)

        _atomic_write(
            manifest_path,
            _json_bytes(manifest),
        )

    except Exception as error:
        recovery_errors = []

        for relative in reversed(written):
            try:
                target = _safe_path(project, relative)
                original = originals[relative]

                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    _atomic_write(target, original)

            except Exception as recovery_error:
                recovery_errors.append(
                    str(recovery_error)
                )

        if recovery_errors:
            raise DeploymentError(
                "Deployment failed; recovery incomplete: "
                + "; ".join(recovery_errors)
            ) from error

        raise DeploymentError(
            "Deployment failed; changes restored"
        ) from error

    return {
        "status": "PASS",
        "files_deployed": len(pending),
        "files_retired": len(retiring),
        "manifest": str(manifest_path),
        "backup": str(backup_root),
    }


def authorize_bootstrap(project: Path) -> bool:
    """Authorize regeneration of an intact managed bootstrap."""

    project = Path(project).absolute()

    manifest_path = _safe_path(
        project,
        ".cidd/deployment-manifest.json",
    )

    manifest = _read_manifest(manifest_path)

    owned = manifest["files"].get("lib/main.dart")

    if owned is None:
        return False

    if (
        not isinstance(owned, dict)
        or owned.get("owner") != "bootstrap"
    ):
        raise DeploymentError(
            "Invalid bootstrap ownership record"
        )

    expected_hash = owned.get("sha256")

    if (
        not isinstance(expected_hash, str)
        or len(expected_hash) != 64
    ):
        raise DeploymentError(
            "Invalid managed bootstrap hash"
        )

    main = _safe_path(
        project,
        "lib/main.dart",
    )

    if not main.is_file():
        raise DeploymentError(
            "Managed bootstrap is missing: lib/main.dart"
        )

    actual_hash = _sha256(main.read_bytes())

    if actual_hash != expected_hash:
        raise DeploymentError(
            "Modified managed bootstrap: lib/main.dart"
        )

    return True


def artifact_hashes(staging: Path, report: dict) -> dict[str, str]:
    paths = [item["path"].replace("\\", "/") for item in report["contracts"]]
    paths += ["lib/main.dart", "pubspec.yaml", "pubspec.lock"]
    if len(set(paths)) != len(paths):
        raise DeploymentError("Duplicate validated artifact path")
    return {rel: _sha256(_safe_path(staging, rel).read_bytes()) for rel in paths}
