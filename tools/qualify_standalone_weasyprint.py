#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Qualify the installed Prodockit wheel on a clean Linux, macOS or Windows guest."""

from __future__ import annotations

import argparse
import ctypes
import importlib.util
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

from pypdf import PdfReader

from prodockit.pdf.node_runtime import cached_node
from prodockit.pdf.runtime_config import ComponentPolicy
from prodockit.pdf.runtime_prepare import current_runtime_environment
from prodockit.pdf.runtime_store import RuntimeStore
from prodockit.pdf.weasyprint_runtime import (
    WindowsWeasyPrintProvider,
    unix_weasyprint_provider,
)

LIBRARIES = {
    "Linux": ("libpango-1.0.so.0", "libharfbuzz.so.0", "libfontconfig.so.1"),
    "Windows": (
        "libpango-1.0-0.dll",
        "libharfbuzz-0.dll",
        "libfontconfig-1.dll",
        "libgobject-2.0-0.dll",
    ),
    "Darwin": ("libpango-1.0.dylib", "libharfbuzz.0.dylib", "libfontconfig.1.dylib"),
}

CONFIG = """[project]
site_name = "Standalone PDF qualification"
nav = ["index.md"]

[project.markdown_extensions.pymdownx.arithmatex]
generic = true

[project.extra]
pdf_math_dir = "formulae"
"""

MARKDOWN = r"""# Standalone PDF qualification

This PDF exercises inline maths $\sqrt{x^2+1}$ in the same sentence.

$$
\int_0^1 x^2\,dx = \frac{1}{3}
$$
"""


def require_clean_guest() -> None:
    system = platform.system()
    if system == "Windows":
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
        print(f"Windows account elevated: {elevated}", flush=True)
        if elevated:
            raise ValueError("run from a non-elevated Windows terminal")
    elif system not in LIBRARIES or os.geteuid() == 0:
        raise ValueError("run as an unprivileged user on Linux or macOS")
    executables = ("node", "npm", "weasyprint", "pandoc") if system == "Windows" else (
        "node", "npm", "weasyprint"
    )
    if any(shutil.which(name) for name in executables):
        raise ValueError("the test environment already exposes a renderer executable or npm")
    if importlib.util.find_spec("weasyprint"):
        raise ValueError("the test environment already exposes Python WeasyPrint")
    if os.environ.get("SUDO_UID"):
        raise ValueError("run directly as the test user")
    load_library = ctypes.WinDLL if system == "Windows" else ctypes.CDLL
    for library in LIBRARIES[system]:
        try:
            load_library(library)
        except OSError:
            continue
        raise ValueError(f"the host dynamic loader can already load {library}")


def verify_inventory(bundle: Path) -> list[dict[str, object]]:
    """Require reviewed component coverage for shipped native binaries."""
    data = json.loads((bundle / "inventory.json").read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("the runtime is missing its component inventory")
    covered = set()
    for component in data:
        name = component.get("name", "Unnamed component")
        if not component.get("version") or not component.get("licenses"):
            raise ValueError(f"{name} lacks a version or licence")
        notices = [
            item["value"]
            for item in component.get("properties", [])
            if item.get("name") == "prodockit:licence-notice"
        ]
        for notice in notices:
            path = (bundle / notice).resolve()
            if not path.is_relative_to(bundle.resolve()) or not path.is_file():
                raise ValueError(f"{name} refers to a missing or external licence notice")
        if not notices:
            raise ValueError(f"{name} has no bundled licence notice")
        for item in component.get("evidence", {}).get("occurrences", []):
            path = (bundle / item["location"]).resolve()
            if not path.is_relative_to(bundle.resolve()) or not path.is_file():
                raise ValueError(f"{name} refers to a missing or external file")
            covered.add(path)
    native = {bundle / "renderer", *bundle.glob("fonts/*.ttf"), *bundle.glob("fonts/*.otf")}
    for path in (bundle / "_internal").rglob("*"):
        if path.is_file() and (
            path.suffix in {".so", ".dylib"} or ".so." in path.name or path.name == "Python"
        ):
            native.add(path)
    missing = sorted(
        str(path.relative_to(bundle)) for path in native if path.resolve() not in covered
    )
    if missing:
        raise ValueError("inventory has no owner for: " + ", ".join(missing))
    return data


def verify_windows_inventory(root: Path, inventory: list[dict[str, object]]) -> None:
    if not inventory:
        raise ValueError("the SBOM is missing the reviewed Windows component inventory")
    covered = set()
    for component in inventory:
        if not component["licenses"]:
            raise ValueError(f"{component['name']} lacks a licence")
        evidence = component.get("evidence")
        if not isinstance(evidence, dict):
            raise ValueError(f"{component['name']} lacks archive evidence")
        for item in evidence.get("occurrences", []):
            location = item["location"]
            if "!/" in location:  # A module in the frozen executable's PYZ archive.
                location = location.split("!/", 1)[0]
            path = (root / location).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                raise ValueError(
                    f"{component['name']} refers to a missing archive member: {location}"
                )
            covered.add(path)
    binaries = {
        path.resolve()
        for path in (root / "onedir").rglob("*")
        if path.suffix.lower() in {".exe", ".dll", ".pyd", ".zip"}
    }
    if missing := binaries - covered:
        raise ValueError("the Windows SBOM is missing these binaries: " + ", ".join(
            sorted(str(path.relative_to(root)) for path in missing)
        ))


def qualify(root: Path) -> None:
    require_clean_guest()
    environment = current_runtime_environment()
    windows = environment.system == "windows"
    provider = (
        WindowsWeasyPrintProvider() if windows else unix_weasyprint_provider(environment)
    )
    if provider is None:
        raise ValueError("the installed wheel has no standalone bundle for this host")
    descriptor = provider.resolve(ComponentPolicy("supported"), environment)
    root.mkdir()
    docs = root / "docs"
    docs.mkdir()
    config = CONFIG
    if windows:
        config = config.replace('nav = ["index.md"]', 'nav = ["index.md", "details.md"]')
        (docs / "details.md").write_text(
            "# Windows PDF second chapter\n\nComplete project build.\n", encoding="utf-8"
        )
    (root / "zensical.toml").write_text(config, encoding="utf-8")
    (docs / "index.md").write_text(MARKDOWN, encoding="utf-8")
    subprocess.run(["zensical", "build", "--clean", "--strict"], cwd=root, check=True)
    if RuntimeStore(root).root.exists():
        raise ValueError("the PDF runtime cache must be empty before the first PDF build")
    subprocess.run(["pdk", "pdf"], cwd=root, check=True)

    output = docs / "site_documentation.pdf"
    document = PdfReader(output)
    text = "\n".join(page.extract_text() for page in document.pages)
    if "Standalone PDF qualification" not in text or "exercises inline maths" not in text:
        raise ValueError("the qualification document is missing from the generated PDF")
    cover = document.pages[0]
    fonts = cover["/Resources"]["/Font"]
    if not any("Inter" in str(font.get_object()["/BaseFont"]) for font in fonts.values()):
        raise ValueError("the PDF cover is missing its managed Inter font")
    cover_lines = cover.extract_text(extraction_mode="layout").splitlines()
    if not any(
        "exercises inline maths" in line and "in the same sentence" in line
        for line in cover_lines
    ):
        raise ValueError("the inline formula split the sentence across lines")
    if windows and "Complete project build" not in text:
        raise ValueError("the Windows PDF must include both chapters")
    formulae = sorted((root / "formulae").glob("formula_*.svg"))
    if len(formulae) != 2 or any(
        "<path" not in path.read_text(encoding="utf-8") for path in formulae
    ):
        raise ValueError("expected two rendered MathJax SVGs")
    store = RuntimeStore(root)
    renderer = store.active_for(descriptor)
    if renderer is None or cached_node(store, environment) is None:
        raise ValueError("the expected managed WeasyPrint and Node.js caches were not activated")
    report = subprocess.check_output(["pdk", "--sbom"], cwd=root, encoding="utf-8")
    bom = json.loads(report)
    if bom.get("bomFormat") != "CycloneDX" or bom.get("specVersion") != "1.6":
        raise ValueError("expected a CycloneDX 1.6 SBOM")
    installed = next(
        (item for item in bom["components"] if item["name"] == "weasyprint"), {}
    )
    if installed.get("hashes") != [{"alg": "SHA-256", "content": descriptor.sha256}]:
        raise ValueError("the SBOM does not identify the verified archive")
    if windows:
        inventory = installed.get("components", [])
        verify_windows_inventory(renderer.path, inventory)
    else:
        inventory = verify_inventory(renderer.path / "weasyprint")
        if installed.get("components") != inventory:
            raise ValueError("the application SBOM differs from the audited archive inventory")
    licences = subprocess.check_output(["pdk", "--license"], cwd=root, encoding="utf-8")
    if windows:
        truststore = next(
            (item for item in bom["components"] if item["name"].lower() == "truststore"), {}
        )
        if not truststore.get("licenses") or (
            f"truststore {truststore['version']}\t".lower() not in licences.lower()
        ):
            raise ValueError("the Windows reports are missing the truststore licence")
    for component in inventory:
        name_and_version = f"{component['name']} {component.get('version', '')}".rstrip()
        if f"{name_and_version}\t" not in licences:
            raise ValueError(f"missing licence report entry for {component['name']}")
    (root / "qualification-licences.tsv").write_text(licences, encoding="utf-8")
    (root / "qualification.cdx.json").write_text(report, encoding="utf-8")
    require_clean_guest()
    print(f"Qualified {descriptor.sha256} on {platform.platform()}")
    print(f"Both reports cover all {len(inventory)} audited renderer components")
    print(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_project_directory", type=Path)
    args = parser.parse_args()
    try:
        qualify(args.new_project_directory.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
