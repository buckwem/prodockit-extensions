# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from prodockit.cli import main
from prodockit.inventory import licence_lines


def test_cyclonedx_option_runs_without_a_project(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(main, ["--sbom"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.output)
    assert document["bomFormat"] == "CycloneDX"
    assert document["specVersion"] == "1.6"
    assert document["metadata"]["component"]["name"] == "Prodockit"
    names = {component["name"] for component in document["components"]}
    assert {"Python", "mathjax", "mermaid", "fonts"} <= names
    fonts = next(component for component in document["components"] if component["name"] == "fonts")
    assert [reference["url"] for reference in fonts["externalReferences"]] == [
        "https://github.com/rsms/inter/releases/download/v4.1/Inter-4.1.zip",
        "https://github.com/JetBrains/JetBrainsMono/releases/download/v2.304/JetBrainsMono-2.304.zip",
    ]
    references = {component["bom-ref"] for component in document["components"]} | {"prodockit"}
    for dependency in document["dependencies"]:
        assert dependency["ref"] in references
        assert set(dependency["dependsOn"]) <= references
    assert list(tmp_path.iterdir()) == []


def test_license_option_runs_without_a_project(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(main, ["--license"])
    assert result.exit_code == 0, result.output
    assert "Prodockit " in result.output and "\tMIT" in result.output
    assert "mathjax " in result.output and "\tApache-2.0" in result.output
    assert list(tmp_path.iterdir()) == []


def test_licence_listing_includes_spdx_ids_from_bundled_components() -> None:
    bundle = {
        "name": "WeasyPrint",
        "version": "70.0",
        "components": [
            {"name": "PyInstaller", "licenses": [{"license": {"id": "GPL-2.0-or-later"}}]}
        ],
    }
    assert licence_lines({"metadata": {"component": bundle}, "components": []}) == [
        "WeasyPrint 70.0\tLicence metadata unavailable",
        "PyInstaller\tGPL-2.0-or-later",
    ]


def test_windows_inventory_is_available_before_download_only_for_audited_archive(
    monkeypatch, tmp_path
) -> None:
    from prodockit import inventory
    from prodockit.pdf import weasyprint_runtime
    from prodockit.pdf.runtime_prepare import RuntimeEnvironment

    environment = RuntimeEnvironment("windows", "amd64", "cpython", "3.14")
    monkeypatch.setattr(inventory, "current_runtime_environment", lambda: environment)
    bom = inventory.cyclonedx(tmp_path)
    component = next(
        item for item in bom["components"] if item["bom-ref"].startswith("runtime:weasyprint:")
    )
    names = {item["name"] for item in component["components"]}
    assert {"CPython", "Pango and PangoFT2", "Microsoft Universal CRT"} <= names
    assert len(names) == len(component["components"])
    assert "CPython 3.14.7\tPSF-2.0" in licence_lines(bom)
    assert list(tmp_path.iterdir()) == []

    monkeypatch.setattr(weasyprint_runtime, "WEASYPRINT_ASSET_SHA256", "a" * 64)
    bom = inventory.cyclonedx(tmp_path)
    component = next(
        item for item in bom["components"] if item["bom-ref"].startswith("runtime:weasyprint:")
    )
    assert "components" not in component


def test_unix_release_manifest_selects_standalone_renderer(monkeypatch, tmp_path) -> None:
    from prodockit.pdf import weasyprint_runtime
    from prodockit.pdf.runtime_config import ComponentPolicy
    from prodockit.pdf.runtime_prepare import (
        RuntimeEnvironment,
        default_runtime_providers,
        standalone_weasyprint_available,
    )

    manifest = tmp_path / "weasyprint_bundles.json"
    url = (
        "https://github.com/buckwem/prodockit-extensions/releases/download/"
        "test/weasyprint-linux-arm64.tar.gz"
    )
    manifest.write_text(
        json.dumps(
            {"linux-arm64": {"url": url, "size": 100, "sha256": "a" * 64, "minimum_glibc": "2.43"}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(weasyprint_runtime, "BUNDLE_MANIFEST", manifest)

    environment = RuntimeEnvironment("linux", "aarch64", "cpython", "3.12", "2.43")
    assert standalone_weasyprint_available(environment)
    provider = default_runtime_providers(environment)["weasyprint"]
    descriptor = provider.resolve(ComponentPolicy("supported"), environment)
    descriptor.validate()
    assert descriptor.source_url == url
    assert descriptor.archive_format == "tar"
    assert "weasyprint/inventory.json" in descriptor.expected_paths
    assert not standalone_weasyprint_available(
        RuntimeEnvironment("linux", "x86_64", "cpython", "3.12")
    )


@pytest.mark.parametrize(
    ("system", "architecture", "abi", "available"),
    [
        ("linux", "amd64", "2.39", True),
        ("linux", "x86_64", "2.38", False),
        ("linux", "x86_64", None, False),
        ("linux", "x86_64", "musl", False),
        ("linux", "aarch64", "2.43", True),
        ("linux", "arm64", "2.42", False),
        ("linux", "arm64", "2.9", False),
        ("darwin", "arm64", "26.0.0", True),
        ("darwin", "arm64", "25.9", False),
        ("darwin", "x86_64", "26.0", False),
    ],
)
def test_published_bundle_respects_host_abi(system, architecture, abi, available) -> None:
    from prodockit.pdf.runtime_prepare import RuntimeEnvironment, default_runtime_providers

    environment = RuntimeEnvironment(system, architecture, "cpython", "3.14", abi)
    assert ("weasyprint" in default_runtime_providers(environment)) is available
