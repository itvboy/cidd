"""HTTP bootstrap ownership and template preservation."""

import json

import pytest

from cidd.engine.bootstrap import (
    BootstrapError,
    bootstrap_flutter,
)


def contract(cid, provider=None, dependencies=()):
    specification = {}

    if provider is not None:
        specification["provider"] = provider

    return {
        "id": cid,
        "specification": json.dumps(specification),
        "dependencies": [
            {"id": dep, "interface": ""}
            for dep in dependencies
        ],
    }


@pytest.fixture
def graph():
    return {
        "contracts": [
            contract("domain.NearbyVendor"),
            contract("domain.NearbyVendorRepository"),
            contract(
                "application.FindNearbyVendors",
                dependencies=[
                    "domain.NearbyVendorRepository",
                ],
            ),
            contract(
                "infrastructure.HttpNearbyVendorRepository",
                provider="http",
                dependencies=[
                    "domain.NearbyVendorRepository",
                ],
            ),
            contract(
                "presentation.DiscoveryView",
                dependencies=[
                    "application.FindNearbyVendors",
                ],
            ),
        ]
    }


def write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


DEFAULT_WIDGET_TEST = """
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:test_app/main.dart';

void main() {
  testWidgets('Counter increments smoke test', (WidgetTester tester) async {
    await tester.pumpWidget(const MyApp());
    expect(find.text('0'), findsOneWidget);
    expect(find.text('1'), findsNothing);
    await tester.tap(find.byIcon(Icons.add));
    await tester.pump();
    expect(find.text('0'), findsNothing);
    expect(find.text('1'), findsOneWidget);
  });
}
"""


def template_main(root):
    return write(
        root,
        "lib/main.dart",
        "class MyApp {} class MyHomePage {}",
    )


def test_http_removes_default_widget_test(tmp_path, graph):
    template_main(tmp_path)

    widget_test = write(
        tmp_path,
        "test/widget_test.dart",
        DEFAULT_WIDGET_TEST,
    )

    report = bootstrap_flutter(graph, tmp_path, "test_app")

    assert report["status"] == "PASS"
    assert not widget_test.exists()

    assert "test/widget_test.dart" in report[
        "template_tests_removed"
    ]


def test_http_preserves_custom_widget_test(tmp_path, graph):
    template_main(tmp_path)

    content = """
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('Custom application test', (tester) async {
    expect(2 + 2, 4);
  });
}
"""

    widget_test = write(
        tmp_path,
        "test/widget_test.dart",
        content,
    )

    report = bootstrap_flutter(graph, tmp_path, "test_app")

    assert report["status"] == "PASS"
    assert widget_test.read_text(encoding="utf-8") == content


def test_http_rejects_custom_main(tmp_path, graph):
    content = "void main() { print('Developer application'); }"

    main = write(tmp_path, "lib/main.dart", content)

    with pytest.raises(BootstrapError):
        bootstrap_flutter(graph, tmp_path, "test_app")

    assert main.read_text(encoding="utf-8") == content


def test_http_preserves_custom_test_using_myapp(tmp_path, graph):
    main = template_main(tmp_path)

    original_main = main.read_bytes()

    content = """
import 'package:flutter_test/flutter_test.dart';
import 'package:test_app/main.dart';

void main() {
  testWidgets('Custom behavior', (tester) async {
    await tester.pumpWidget(const MyApp());
    expect(find.text('Welcome'), findsOneWidget);
  });
}
"""

    widget_test = write(
        tmp_path,
        "test/widget_test.dart",
        content,
    )

    with pytest.raises(BootstrapError):
        bootstrap_flutter(graph, tmp_path, "test_app")

    assert widget_test.read_text(encoding="utf-8") == content
    assert main.read_bytes() == original_main
