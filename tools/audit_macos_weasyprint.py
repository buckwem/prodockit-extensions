#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Trace Mach-O files from PyInstaller's source records and check macOS 15 compatibility."""

from __future__ import annotations

import argparse
import ast
import importlib.metadata as metadata
import json
import re
import sysconfig
from collections import defaultdict
from pathlib import Path

from weasyprint_audit import NOTICE, BundleInventory, digest, output


def toc(path: Path):
    return ast.literal_eval(path.read_text(encoding="utf-8"))[-1]


def audit(bundle: Path, analysis: Path, source_notices: Path, evidence: Path) -> None:
    inventory = BundleInventory(bundle)
    cellar = Path(output("brew", "--cellar").strip())
    installed = json.loads(output("brew", "info", "--json=v2", "--installed"))
    formulae = {formula["name"]: formula for formula in installed["formulae"]}
    site_packages = Path(sysconfig.get_path("purelib"))
    dist_paths = [str(site_packages), str(site_packages / "setuptools" / "_vendor")]
    wheels = {
        Path(distribution.locate_file(file)).resolve(): distribution
        for distribution in metadata.distributions(path=dist_paths)
        for file in distribution.files or ()
    }
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()

    def owner(source: str) -> str | None:
        path = Path(source).resolve()
        if path in wheels:
            return inventory.wheel(wheels[path])
        if not path.is_relative_to(cellar):
            return None
        name, version, *_ = path.relative_to(cellar).parts
        prefix = cellar / name / version
        notices = [
            item
            for directory in (prefix, prefix / "share" / "doc" / name)
            for item in directory.glob("*")
            if NOTICE.search(item.name)
        ]
        source = source_notices / name
        notices.extend(path for path in source.glob("*") if NOTICE.search(path.name))
        notices.extend((source / "LICENSES").glob("*.txt"))
        if name.startswith("python@"):
            notices.append(stdlib / "LICENSE.txt")
        expression = formulae[name]["license"]
        return inventory.record(
            name,
            version,
            [{"expression": expression}] if expression else [],
            notices,
            "Homebrew formula",
        )

    native_owners = defaultdict(set)
    for target, source, kind in toc(analysis / "COLLECT-00.toc"):
        if kind == "SYMLINK":
            continue
        if kind == "EXECUTABLE":
            ref = inventory.wheel(metadata.distribution("pyinstaller"))
            path = bundle / target
        else:
            ref = owner(source)
            path = bundle / "_internal" / target
        if ref is None and kind in {"BINARY", "EXTENSION"}:
            raise ValueError(f"{target} has no identifiable source component: {source}")
        if ref and path.is_file():
            inventory.files[ref].add(path.relative_to(bundle).as_posix())
            if kind in {"BINARY", "EXTENSION", "EXECUTABLE"}:
                native_owners[digest(path)].add(ref)

    for module, source, _kind in toc(analysis / "PYZ-00.toc"):
        if source != "-" and owner(source) is None:
            raise ValueError(f"frozen module {module} has no identifiable source: {source}")
    python = owner(str(stdlib / "os.py"))
    if python is None:
        raise ValueError("cannot determine the bundled Python standard library")
    inventory.files[python].add("_internal/base_library.zip")
    inventory.fonts()

    native = [
        bundle / "renderer",
        *(
            path
            for path in (bundle / "_internal").rglob("*")
            if path.is_file() and (path.suffix in {".so", ".dylib"} or path.name == "Python")
        ),
    ]
    versions = {}
    for path in sorted(native):
        relative = path.relative_to(bundle).as_posix()
        owners = native_owners[digest(path)]
        if len(owners) != 1:
            raise ValueError(f"{relative} has no unique source component: {sorted(owners)}")
        inventory.files[next(iter(owners))].add(relative)
        build = output("vtool", "-arch", "arm64", "-show-build", str(path))
        deployment = re.findall(r"^\s+minos\s+(\d+(?:\.\d+)*)$", build, re.M)
        if not deployment and "LC_VERSION_MIN_MACOSX" in build:
            deployment = re.findall(r"^\s+version\s+(\d+(?:\.\d+)*)$", build, re.M)
        if not deployment or any(
            tuple(map(int, version.split(".")[:2])) > (15, 0) for version in deployment
        ):
            raise ValueError(f"{relative} has an unsupported deployment target: {build}")
        versions[relative] = deployment
    count = inventory.write()
    evidence.write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")
    print(f"Inventoried {count} components and checked {len(versions)} ARM64 Mach-O files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("source_notices", type=Path)
    parser.add_argument("abi_report", type=Path)
    args = parser.parse_args()
    audit(args.bundle, args.analysis, args.source_notices, args.abi_report)
