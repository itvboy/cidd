
"""Deterministic transfer of implementation knowledge between sealed graphs.

Architectural specifications and dependency interfaces remain immutable.
No provider access and no LLM calls.
"""

from __future__ import annotations

import argparse
import json

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from cidd.contracts.sealed import (
    ContractDependency,
    SealedContract,
)

from cidd.contracts.materializer import (
    ContractGraph,
    seal_graph,
    write_graph,
)


class SkillRefreshError(ValueError):
    """Raised when a skill cannot be refreshed safely."""


def load_sealed_graph(path: Path) -> ContractGraph:
    """Load a graph and verify its canonical fingerprint."""

    data = json.loads(path.read_text(encoding="utf-8"))

    if data.get("schema") != "cidd.contract-graph/0.1":
        raise SkillRefreshError("Unsupported graph schema")

    contracts = []

    for entry in data["contracts"]:

        dependencies = tuple(
            ContractDependency(
                contract_id=dependency["id"],
                interface=dependency["interface"],
            )
            for dependency in entry["dependencies"]
        )

        contracts.append(
            SealedContract(
                contract_id=entry["id"],
                language=entry["language"],
                specification=entry["specification"],
                dependencies=dependencies,
                skill=entry["skill"],
            )
        )

    ids = [contract.contract_id for contract in contracts]

    if len(ids) != len(set(ids)):
        raise SkillRefreshError("Duplicate contract IDs")

    graph = seal_graph(
        contracts,
        data.get("presentation"),
    )

    if graph.fingerprint != data["fingerprint"]:
        raise SkillRefreshError(
            f"Graph fingerprint mismatch: {path}"
        )

    if graph.to_dict() != data:
        raise SkillRefreshError(
            f"Unsupported graph data: {path}"
        )

    return graph


def refresh_skills(
    original: ContractGraph,
    donor: ContractGraph,
    contract_ids,
) -> ContractGraph:
    """Replace selected skills without changing architectural intent."""

    selected = set(contract_ids)

    if not selected:
        raise SkillRefreshError(
            "At least one contract must be selected"
        )

    original_index = {
        contract.contract_id: contract
        for contract in original.contracts
    }

    donor_index = {
        contract.contract_id: contract
        for contract in donor.contracts
    }

    if original.presentation != donor.presentation:
        raise SkillRefreshError(
            "Presentation metadata mismatch"
        )

    for contract_id in sorted(selected):

        if contract_id not in original_index:
            raise SkillRefreshError(
                f"Unknown original contract: {contract_id}"
            )

        if contract_id not in donor_index:
            raise SkillRefreshError(
                f"Missing donor contract: {contract_id}"
            )

        old = original_index[contract_id]
        new = donor_index[contract_id]

        if old.language != new.language:
            raise SkillRefreshError(
                f"Language mismatch: {contract_id}"
            )

        if old.specification != new.specification:
            raise SkillRefreshError(
                f"Specification mismatch: {contract_id}"
            )

        if old.dependencies != new.dependencies:
            raise SkillRefreshError(
                f"Dependency mismatch: {contract_id}"
            )

    updated = tuple(
        replace(
            contract,
            skill=donor_index[contract.contract_id].skill,
        )
        if contract.contract_id in selected
        else contract
        for contract in original.contracts
    )

    return seal_graph(
        updated,
        deepcopy(original.presentation),
    )


def main() -> None:

    parser = argparse.ArgumentParser(
        description="CIDD deterministic skill refresh"
    )

    parser.add_argument(
        "--graph",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--donor",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--output",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--contracts",
        required=True,
        nargs="+",
    )

    args = parser.parse_args()

    try:

        if args.output.resolve() in {
            args.graph.resolve(),
            args.donor.resolve(),
        }:
            raise SkillRefreshError(
                "Output must not overwrite an input graph"
            )

        original = load_sealed_graph(args.graph)
        donor = load_sealed_graph(args.donor)

        refreshed = refresh_skills(
            original,
            donor,
            args.contracts,
        )

        for old, new in zip(
            original.contracts,
            refreshed.contracts,
        ):
            status = (
                "REFRESHED"
                if old.skill != new.skill
                else "UNCHANGED"
            )

            print(
                f"[{status}] {new.contract_id}"
            )

        write_graph(refreshed, args.output)

        print(
            f"[PASS] Sealed graph: "
            f"{len(refreshed.contracts)} contracts"
        )

        print(
            f"Fingerprint: {refreshed.fingerprint}"
        )

        print("LLM calls: 0")
        print(f"Written: {args.output}")

    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
    ) as exc:

        parser.exit(1, f"[FAIL] {exc}\n")


if __name__ == "__main__":
    main()
