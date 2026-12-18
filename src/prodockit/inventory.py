# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Read-only inventory of the installed application and its managed runtimes."""

from __future__ import annotations

import json
import platform
from contextlib import suppress
from importlib import metadata
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from prodockit import __version__
from prodockit.pdf.node_runtime import _asset as node_asset
from prodockit.pdf.runtime_config import load_pdf_runtime_config
from prodockit.pdf.runtime_prepare import (
    RuntimeProviderUnavailableError,
    current_runtime_environment,
    default_runtime_providers,
)
from prodockit.pdf.runtime_store import RuntimeStore


def _component(
    name: str, version: str, licence: str, *, kind: str = "library", ref: str = ""
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "type": kind,
        "name": name,
        "version": version,
        "bom-ref": ref or name,
    }
    if licence:
        result["licenses"] = [{"license": {"name": licence}}]
    return result


def distribution_component(dist: metadata.Distribution) -> dict[str, Any]:
    name = dist.metadata["Name"]
    expression = next(iter(dist.metadata.get_all("License-Expression", [])), "")
    licence = expression
    if not licence:
        classifiers = [
            value.rsplit(" :: ", 1)[-1]
            for value in dist.metadata.get_all("Classifier", [])
            if value.startswith("License ::") and value != "License :: OSI Approved"
        ]
        licence = (
            ", ".join(classifiers) or next(iter(dist.metadata.get_all("License", [])), "").strip()
        )
    ref = f"pkg:pypi/{canonicalize_name(name)}@{dist.version}"
    component = _component(name, dist.version, licence, ref=ref)
    component["purl"] = ref
    if expression:
        component["licenses"] = [{"expression": expression}]
    return component


def _python_dependencies(
    names: tuple[str, ...],
) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    components: dict[str, dict[str, Any]] = {}
    edges: dict[str, set[str]] = {}
    remaining = list(names)
    while remaining:
        name = canonicalize_name(remaining.pop())
        if name in components:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        components[name] = distribution_component(dist)
        dependencies = edges[name] = set()
        for raw in dist.requires or ():
            try:
                requirement = Requirement(raw)
            except InvalidRequirement:
                continue
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                dependencies.add(canonicalize_name(requirement.name))
        remaining.extend(dependencies)
    return components, edges


def cyclonedx(project_root: Path | None = None) -> dict[str, Any]:
    root = (project_root or Path.cwd()).resolve()
    application = _component("Prodockit", __version__, "MIT", kind="application", ref="prodockit")
    python, edges = _python_dependencies(("prodockit", "weasyprint", "pymupdf"))
    environment = current_runtime_environment()
    config = load_pdf_runtime_config(root / "zensical.toml")
    store = RuntimeStore(root)
    artifacts = []
    for name, provider in default_runtime_providers(environment).items():
        try:
            artifacts.append(provider.resolve(config.policy_for(name), environment))
        except RuntimeProviderUnavailableError:
            continue
    with suppress(RuntimeProviderUnavailableError):
        artifacts.append(node_asset(environment)[0])
    runtimes = [_component("Python", platform.python_version(), "PSF-2.0", kind="platform")]
    for artifact in artifacts:
        component = _component(
            artifact.component,
            artifact.version,
            artifact.licence,
            ref=f"runtime:{artifact.component}:{artifact.sha256}",
        )
        component["hashes"] = [{"alg": "SHA-256", "content": artifact.sha256}]
        # The combined fonts descriptor records two separately distributed archives.
        component["externalReferences"] = [
            {"type": "distribution", "url": url} for url in artifact.source_url.split(" + ")
        ]
        component["scope"] = "optional"
        if artifact.component == "weasyprint":
            if environment.system == "windows":
                inventory = Path(__file__).with_name("pdf") / "weasyprint_windows_inventory.json"
                reviewed = json.loads(inventory.read_text(encoding="utf-8"))
                if reviewed["sha256"] == artifact.sha256:
                    component["components"] = reviewed["components"]
                    component["properties"] = [{
                        "name": "prodockit:inventory-coverage",
                        "value": reviewed["coverage"],
                    }]
            elif (cached := store.active_for(artifact)):
                inventory = cached.path / "weasyprint" / "inventory.json"
                if inventory.is_file():
                    component["components"] = json.loads(inventory.read_text(encoding="utf-8"))
        runtimes.append(component)
    components = [component for name, component in sorted(python.items()) if name != "prodockit"]
    components.extend(runtimes)
    references = {name: component["bom-ref"] for name, component in python.items()}
    references["prodockit"] = application["bom-ref"]
    dependencies = [
        {
            "ref": references[name],
            "dependsOn": sorted(
                references[dependency] for dependency in declared if dependency in references
            ),
        }
        for name, declared in sorted(edges.items())
    ]
    root_edge = next((edge for edge in dependencies if edge["ref"] == "prodockit"), None)
    if root_edge is None:
        root_edge = {"ref": "prodockit", "dependsOn": []}
        dependencies.append(root_edge)
    optional_python = [references[name] for name in ("weasyprint", "pymupdf") if name in references]
    root_edge["dependsOn"] = sorted(
        {*root_edge["dependsOn"], *(item["bom-ref"] for item in runtimes), *optional_python}
    )
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {"component": application},
        "components": components,
        "dependencies": dependencies,
        "compositions": [{"aggregate": "incomplete", "assemblies": ["prodockit"]}],
    }


def licence_lines(bom: dict[str, Any]) -> list[str]:
    lines = []
    remaining = [bom["metadata"]["component"], *bom["components"]]
    while remaining:
        component = remaining.pop(0)
        licences = []
        for item in component.get("licenses", []):
            licence = item.get("license", {})
            label = item.get("expression") or licence.get("id") or licence.get("name")
            if label:
                licences.append(label)
        version = component.get("version", "")
        lines.append(
            f"{component['name']} {version}".rstrip()
            + "\t"
            + (", ".join(licences) or "Licence metadata unavailable")
        )
        remaining[0:0] = component.get("components", [])
    return lines
