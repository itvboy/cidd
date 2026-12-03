import pytest

from cidd.engine.generation import GenerationError
from cidd.engine.selective import plan


def make_contract(contract_id):
    return {
        "id": contract_id,
        "language": "dart",
        "specification": "{}",
        "skill": "",
        "dependencies": [],
    }


def make_baseline():
    graph = {
        "contracts": [
            make_contract("domain.Ride"),
            make_contract("presentation.DriverView"),
            make_contract("presentation.PassengerView"),
        ],
    }

    manifest = {
        "results": [
            {
                "id": contract["id"],
                "status": "GENERATED",
                "path": contract["id"] + ".dart",
            }
            for contract in graph["contracts"]
        ],
    }

    return graph, manifest


def test_force_single_contract():
    graph, manifest = make_baseline()

    decisions = plan(
        graph,
        graph,
        manifest,
        force_contracts={"presentation.DriverView"},
    )

    assert decisions == {
        "domain.Ride": "UNCHANGED",
        "presentation.DriverView": "FORCED",
        "presentation.PassengerView": "UNCHANGED",
    }


def test_force_multiple_contracts():
    graph, manifest = make_baseline()

    decisions = plan(
        graph,
        graph,
        manifest,
        force_contracts={
            "presentation.DriverView",
            "presentation.PassengerView",
        },
    )

    assert decisions == {
        "domain.Ride": "UNCHANGED",
        "presentation.DriverView": "FORCED",
        "presentation.PassengerView": "FORCED",
    }


def test_reject_unknown_forced_contract():
    graph, manifest = make_baseline()

    with pytest.raises(
        GenerationError,
        match="Unknown contracts requested for regeneration",
    ):
        plan(
            graph,
            graph,
            manifest,
            force_contracts={"presentation.UnknownView"},
        )
