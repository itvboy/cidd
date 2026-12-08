from dataclasses import FrozenInstanceError
import pytest
from cidd.contracts.sealed import ContractDependency, SealedContract
from cidd.workers.isolated import IsolatedWorker
from cidd.providers.base import LLMProvider, LLMResponse


class SpyProvider(LLMProvider):
    def __init__(self):
        self.calls = []

    def generate(self, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        return LLMResponse(content="class Ride: pass", input_tokens=20, output_tokens=5)


def test_isolation_and_metrics():
    provider = SpyProvider()
    worker = IsolatedWorker(provider)
    contract = SealedContract("ride", "python", "Implement Ride", (
        ContractDependency("repository", "get_by_id(id) -> Ride"),
    ))
    result = worker.generate(contract)
    assert result.contract_id == "ride"
    assert result.response.input_tokens == 20
    assert "Implement Ride" in provider.calls[0][1]
    assert "get_by_id(id) -> Ride" in provider.calls[0][1]
    assert "repository path" not in provider.calls[0][1]


def test_contract_immutable_and_dependencies_copied():
    deps = [ContractDependency("driver", "class Driver: ...")]

    contract = SealedContract(
        "ride",
        "python",
        "Ride",
        deps,  # type: ignore[arg-type]
    )

    deps.clear()
    assert len(contract.dependencies) == 1

    with pytest.raises(FrozenInstanceError):
        setattr(contract, "specification", "tampered")

def test_no_dependency_code_or_repository_access():
    class ExplodingProvider(LLMProvider):
        def generate(self, system_prompt, user_prompt):
            assert "secret_implementation" not in user_prompt
            assert "authorized interface" in user_prompt
            return LLMResponse(content="ok")
    contract = SealedContract("app", "python", "Implement app", (
        ContractDependency("domain", "authorized interface"),
    ))
    assert IsolatedWorker(ExplodingProvider()).generate(contract).response.content == "ok"


def test_structured_worker_response():
    import json

    class StructuredProvider(LLMProvider):
        def generate(self, system_prompt, user_prompt):
            assert "OUTPUT PROTOCOL" in system_prompt

            return LLMResponse(
                content=json.dumps({
                    "schema": "cidd.worker-response/0.2",
                    "contract_id": "domain.Counter",
                    "status": "completed",
                    "imports": [],
                    "dependencies": [],
                    "code": "class Counter {}",
                    "issues": [],
                    "comments": [],
                }),
                input_tokens=100,
                output_tokens=50,
            )

    contract = SealedContract(
        "domain.Counter",
        "dart",
        "Implement Counter",
        (),
    )

    worker = IsolatedWorker(
        StructuredProvider(),
        structured=True,
    )

    result = worker.generate(contract)

    assert result.structured is not None
    assert result.structured.code == "class Counter {}"
    assert result.response.input_tokens == 100
    assert result.response.output_tokens == 50

def test_dart_canonical_import_mappings():
    provider = SpyProvider()

    contract = SealedContract(
        "application.AcceptRide",
        "dart",
        "Implement AcceptRide",
        (
            ContractDependency(
                "domain.Ride",
                "class Ride {}",
            ),
            ContractDependency(
                "domain.RideRepository",
                "abstract class RideRepository {}",
            ),
        ),
    )

    worker = IsolatedWorker(
        provider,
        package_name="taxicat_mobile",
    )

    worker.generate(contract)

    prompt = provider.calls[0][1]

    assert "DART PACKAGE NAME: taxicat_mobile" in prompt
    assert "DART IMPORT MAPPINGS:" in prompt

    assert (
        "[domain.Ride]\n"
        "import 'package:taxicat_mobile/domain/ride.dart';"
    ) in prompt

    assert (
        "[domain.RideRepository]\n"
        "import 'package:taxicat_mobile/domain/ride_repository.dart';"
    ) in prompt

    assert len(provider.calls) == 1


@pytest.mark.parametrize(
    "package_name",
    (
        "radar_botanero",
        "business_app",
        "custom_project",
    ),
)
def test_dart_custom_package_name(package_name):
    provider = SpyProvider()

    contract = SealedContract(
        "application.GetProduct",
        "dart",
        "Implement GetProduct",
        (
            ContractDependency(
                "domain.Product",
                "class Product {}",
            ),
        ),
    )

    worker = IsolatedWorker(
        provider,
        package_name=package_name,
    )

    worker.generate(contract)

    prompt = provider.calls[0][1]

    assert f"DART PACKAGE NAME: {package_name}" in prompt

    assert (
        f"import 'package:{package_name}/domain/product.dart';"
    ) in prompt

    assert "package:taxicat_mobile/" not in prompt
    assert "package:app/" not in prompt


def test_dart_mappings_only_direct_dependencies():
    provider = SpyProvider()

    contract = SealedContract(
        "application.GetProduct",
        "dart",
        "Implement GetProduct",
        (
            ContractDependency(
                "domain.Product",
                "class Product {}",
            ),
        ),
    )

    worker = IsolatedWorker(
        provider,
        package_name="business_app",
    )

    worker.generate(contract)

    prompt = provider.calls[0][1]

    mappings = prompt.split(
        "DART IMPORT MAPPINGS:",
        1,
    )[1]

    assert mappings.count("import 'package:") == 1

    assert (
        "package:business_app/domain/product.dart"
        in mappings
    )

    assert (
        "package:business_app/application/get_product.dart"
        not in mappings
    )

    assert "domain.Customer" not in mappings
    assert "infrastructure.Database" not in mappings


def test_dart_without_dependencies():
    provider = SpyProvider()

    contract = SealedContract(
        "domain.Product",
        "dart",
        "Implement Product",
        (),
    )

    worker = IsolatedWorker(
        provider,
        package_name="business_app",
    )

    worker.generate(contract)

    prompt = provider.calls[0][1]

    assert "DART PACKAGE NAME: business_app" in prompt

    mappings = prompt.split(
        "DART IMPORT MAPPINGS:",
        1,
    )[1].strip()

    assert mappings == "None"
    assert "import 'package:" not in mappings


def test_dart_without_package_name():
    provider = SpyProvider()

    contract = SealedContract(
        "application.GetProduct",
        "dart",
        "Implement GetProduct",
        (
            ContractDependency(
                "domain.Product",
                "class Product {}",
            ),
        ),
    )

    worker = IsolatedWorker(provider)

    worker.generate(contract)

    prompt = provider.calls[0][1]

    assert "DART PACKAGE NAME:" not in prompt
    assert "DART IMPORT MAPPINGS:" not in prompt

    assert "class Product {}" in prompt
    assert len(provider.calls) == 1


@pytest.mark.parametrize(
    "language",
    ("python", "go"),
)
def test_non_dart_without_import_mappings(language):
    provider = SpyProvider()

    contract = SealedContract(
        "application.GetProduct",
        language,
        "Implement GetProduct",
        (
            ContractDependency(
                "domain.Product",
                "Product interface",
            ),
        ),
    )

    worker = IsolatedWorker(
        provider,
        package_name="business_app",
    )

    worker.generate(contract)

    prompt = provider.calls[0][1]

    assert "DART PACKAGE NAME:" not in prompt
    assert "DART IMPORT MAPPINGS:" not in prompt

    assert "Product interface" in prompt
    assert len(provider.calls) == 1
