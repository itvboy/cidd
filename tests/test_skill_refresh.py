
from dataclasses import replace

import pytest

from cidd.contracts.sealed import (
    SealedContract,
    ContractDependency,
)

from cidd.contracts.materializer import (
    seal_graph,
    write_graph,
)

from cidd.contracts.skill_refresh import (
    refresh_skills,
    load_sealed_graph,
    SkillRefreshError,
)


@pytest.fixture
def graphs():

    domain = SealedContract(
        "domain.Ride",
        "dart",
        '{"name":"Ride"}',
        (),
        "Entity skill",
    )

    driver = SealedContract(
        "presentation.DriverView",
        "dart",
        '{"name":"DriverView"}',
        (
            ContractDependency(
                "domain.Ride",
                "class Ride {}",
            ),
        ),
        "Old Mapbox API",
    )

    passenger = SealedContract(
        "presentation.PassengerView",
        "dart",
        '{"name":"PassengerView"}',
        (),
        "Old Mapbox API",
    )

    original = seal_graph(
        (domain, driver, passenger)
    )

    donor = seal_graph(
        (
            domain,
            replace(driver, skill="New Mapbox API"),
            replace(passenger, skill="New Mapbox API"),
        )
    )

    return original, donor


def test_selective_refresh(graphs):

    original, donor = graphs

    refreshed = refresh_skills(
        original,
        donor,
        ["presentation.DriverView"],
    )

    assert refreshed.contracts[0] == original.contracts[0]
    assert refreshed.contracts[1] == donor.contracts[1]
    assert refreshed.contracts[2] == original.contracts[2]


def test_preserves_architecture(graphs):

    original, donor = graphs

    refreshed = refresh_skills(
        original,
        donor,
        ["presentation.DriverView"],
    )

    for old, new in zip(
        original.contracts,
        refreshed.contracts,
    ):
        assert old.contract_id == new.contract_id
        assert old.language == new.language
        assert old.specification == new.specification
        assert old.dependencies == new.dependencies


def test_original_unchanged(graphs):

    original, donor = graphs

    snapshot = original.to_dict()

    refresh_skills(
        original,
        donor,
        ["presentation.DriverView"],
    )

    assert original.to_dict() == snapshot


def test_fingerprint_changes(graphs):

    original, donor = graphs

    refreshed = refresh_skills(
        original,
        donor,
        ["presentation.DriverView"],
    )

    assert refreshed.fingerprint != original.fingerprint


def test_deterministic_refresh(graphs):

    original, donor = graphs

    selected = ["presentation.DriverView"]

    first = refresh_skills(original, donor, selected)
    second = refresh_skills(original, donor, selected)

    assert first == second


def test_idempotent_refresh(graphs):

    original, donor = graphs

    selected = ["presentation.DriverView"]

    first = refresh_skills(original, donor, selected)
    second = refresh_skills(first, donor, selected)

    assert first == second


def test_unchanged_skill_preserves_fingerprint(graphs):

    original, _ = graphs

    refreshed = refresh_skills(
        original,
        original,
        ["presentation.DriverView"],
    )

    assert refreshed.fingerprint == original.fingerprint


def test_reject_unknown_contract(graphs):

    original, donor = graphs

    with pytest.raises(SkillRefreshError):
        refresh_skills(
            original,
            donor,
            ["presentation.Unknown"],
        )


def test_reject_specification_change(graphs):

    original, donor = graphs

    modified = list(donor.contracts)

    modified[1] = replace(
        modified[1],
        specification='{"name":"DifferentView"}',
    )

    donor = seal_graph(modified)

    with pytest.raises(
        SkillRefreshError,
        match="Specification mismatch",
    ):
        refresh_skills(
            original,
            donor,
            ["presentation.DriverView"],
        )


def test_reject_dependency_change(graphs):

    original, donor = graphs

    modified = list(donor.contracts)

    modified[1] = replace(
        modified[1],
        dependencies=(),
    )

    donor = seal_graph(modified)

    with pytest.raises(
        SkillRefreshError,
        match="Dependency mismatch",
    ):
        refresh_skills(
            original,
            donor,
            ["presentation.DriverView"],
        )


def test_graph_roundtrip(graphs, tmp_path):

    original, _ = graphs

    path = tmp_path / "graph.json"

    write_graph(original, path)

    loaded = load_sealed_graph(path)

    assert loaded == original


def test_reject_invalid_fingerprint(graphs, tmp_path):

    import json

    original, _ = graphs

    data = original.to_dict()
    data["fingerprint"] = "invalid"

    path = tmp_path / "graph.json"

    path.write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    with pytest.raises(
        SkillRefreshError,
        match="fingerprint mismatch",
    ):
        load_sealed_graph(path)
