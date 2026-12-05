
import pytest

from cidd.contracts.presentation_interface import (
    derive_presentation_interface,
)
from cidd.genome.parser import GenomeError


def test_passenger_constructor():
    interface = derive_presentation_interface(
        "presentation.PassengerView",
        [
            "application.RequestRide",
            "application.GetRideStatus",
            "application.CancelRide",
            "domain.Ride",
        ],
    )

    declaration = interface.declaration()

    assert "final RequestRide requestRide;" in declaration
    assert "final GetRideStatus getRideStatus;" in declaration
    assert "final CancelRide cancelRide;" in declaration

    assert "required this.requestRide," in declaration
    assert "required this.getRideStatus," in declaration
    assert "required this.cancelRide," in declaration

    assert "final Ride " not in declaration


def test_bootstrap_invocation():
    interface = derive_presentation_interface(
        "presentation.PassengerView",
        [
            "application.RequestRide",
            "application.GetRideStatus",
            "application.CancelRide",
        ],
    )

    assert interface.invocation() == (
        "PassengerView("
        "requestRide: RequestRide(repository), "
        "getRideStatus: GetRideStatus(repository), "
        "cancelRide: CancelRide(repository))"
    )


def test_screen_without_use_cases():
    interface = derive_presentation_interface(
        "presentation.RoleSelectionView",
        [],
    )

    assert interface.parameters == ()
    assert interface.invocation() == "RoleSelectionView()"
    assert "super.key," in interface.declaration()


def test_domain_dependencies_are_not_injected():
    interface = derive_presentation_interface(
        "presentation.RideView",
        [
            "domain.Ride",
            "domain.RideRepository",
        ],
    )

    assert interface.parameters == ()


def test_driver_constructor():
    interface = derive_presentation_interface(
        "presentation.DriverView",
        [
            "application.ListAvailableRides",
            "application.AcceptRide",
            "application.StartRide",
            "application.CompleteRide",
            "domain.Ride",
        ],
    )

    assert len(interface.parameters) == 4

    assert [
        parameter.parameter_name
        for parameter in interface.parameters
    ] == [
        "listAvailableRides",
        "acceptRide",
        "startRide",
        "completeRide",
    ]


def test_preserves_dependency_order():
    interface = derive_presentation_interface(
        "presentation.ExampleView",
        [
            "application.Zebra",
            "application.Alpha",
        ],
    )

    assert [
        parameter.type_name
        for parameter in interface.parameters
    ] == ["Zebra", "Alpha"]


def test_deterministic_derivation():
    dependencies = [
        "application.RequestRide",
        "application.CancelRide",
    ]

    first = derive_presentation_interface(
        "presentation.PassengerView",
        dependencies,
    )

    second = derive_presentation_interface(
        "presentation.PassengerView",
        dependencies,
    )

    assert first == second
    assert first.declaration() == second.declaration()
    assert first.invocation() == second.invocation()


def test_reject_duplicate_dependencies():
    with pytest.raises(GenomeError):
        derive_presentation_interface(
            "presentation.PassengerView",
            [
                "application.RequestRide",
                "application.RequestRide",
            ],
        )


def test_reject_invalid_screen_name():
    with pytest.raises(GenomeError):
        derive_presentation_interface(
            "presentation.invalid-view",
            [],
        )


def test_reject_invalid_use_case_name():
    with pytest.raises(GenomeError):
        derive_presentation_interface(
            "presentation.PassengerView",
            ["application.invalid-use-case"],
        )


def test_reject_wrong_contract_layer():
    with pytest.raises(GenomeError):
        derive_presentation_interface(
            "domain.Ride",
            [],
        )


def test_reject_reserved_parameter_name():
    with pytest.raises(GenomeError):
        derive_presentation_interface(
            "presentation.ExampleView",
            ["application.Key"],
        )



from cidd.contracts.materializer import (
    _resolve_public_interface,
)


def test_materializer_seals_presentation_interface():
    entry = {
        "name": "PassengerView",
        "depends_on": [
            "application.RequestRide",
            "application.GetRideStatus",
            "application.CancelRide",
        ],
    }

    declaration = _resolve_public_interface(
        identifier="presentation.PassengerView",
        entry=entry,
        layer="presentation",
        language="dart",
        known_entities=set(),
        repository_names=set(),
    )

    expected = derive_presentation_interface(
        "presentation.PassengerView",
        entry["depends_on"],
    )

    assert declaration == expected.declaration()


def test_materializer_and_bootstrap_agree():
    dependencies = [
        "application.RequestRide",
        "application.GetRideStatus",
        "application.CancelRide",
    ]

    entry = {
        "name": "PassengerView",
        "depends_on": dependencies,
    }

    declaration = _resolve_public_interface(
        identifier="presentation.PassengerView",
        entry=entry,
        layer="presentation",
        language="dart",
        known_entities=set(),
        repository_names=set(),
    )

    # Simulate the additional public type dependencies
    # present in a fully materialized graph.
    bootstrap_interface = derive_presentation_interface(
        "presentation.PassengerView",
        dependencies + ["domain.Ride"],
    )

    assert declaration == bootstrap_interface.declaration()

    assert bootstrap_interface.invocation() == (
        "PassengerView("
        "requestRide: RequestRide(repository), "
        "getRideStatus: GetRideStatus(repository), "
        "cancelRide: CancelRide(repository))"
    )


def test_materializer_rejects_incompatible_interface():
    entry = {
        "name": "PassengerView",
        "depends_on": ["application.RequestRide"],
        "interface": "class PassengerView { PassengerView(); }",
    }

    with pytest.raises(
        GenomeError,
        match="explicit interface disagrees",
    ):
        _resolve_public_interface(
            identifier="presentation.PassengerView",
            entry=entry,
            layer="presentation",
            language="dart",
            known_entities=set(),
            repository_names=set(),
        )


def test_materializer_accepts_matching_explicit_interface():
    dependencies = ["application.RequestRide"]

    expected = derive_presentation_interface(
        "presentation.PassengerView",
        dependencies,
    ).declaration()

    entry = {
        "name": "PassengerView",
        "depends_on": dependencies,
        "interface": expected,
    }

    actual = _resolve_public_interface(
        identifier="presentation.PassengerView",
        entry=entry,
        layer="presentation",
        language="dart",
        known_entities=set(),
        repository_names=set(),
    )

    assert actual == expected


def test_materializer_seals_screen_without_use_cases():
    declaration = _resolve_public_interface(
        identifier="presentation.RoleSelectionView",
        entry={"name": "RoleSelectionView"},
        layer="presentation",
        language="dart",
        known_entities=set(),
        repository_names=set(),
    )

    assert isinstance(declaration, str)
    assert "const RoleSelectionView({" in declaration
    assert "super.key," in declaration
    assert "required this." not in declaration


def test_presentation_derivation_does_not_affect_go():
    declaration = _resolve_public_interface(
        identifier="presentation.ExampleView",
        entry={"name": "ExampleView"},
        layer="presentation",
        language="go",
        known_entities=set(),
        repository_names=set(),
    )

    assert declaration is None
