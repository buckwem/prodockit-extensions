#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Trace a standalone renderer built with Ubuntu packages and Python wheels."""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import json
import platform
import re
import subprocess
from collections import defaultdict
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader
from weasyprint_audit import BundleInventory, digest, labels, output

GLIBC = re.compile(r"\bGLIBC_(\d+\.\d+(?:\.\d+)?)\b")


def audit(bundle: Path, evidence: Path) -> None:
    inventory = BundleInventory(bundle)
    elf_versions = {}
    cache = defaultdict(set)
    for line in output("ldconfig", "-p").splitlines():
        if " => " in line:
            soname, location = line.strip().split(" => ")
            native = Path(location).resolve()
            cache[soname.split()[0]].add(native)
            cache[native.name].add(native)

    def deb(package):
        name = package.split(":")[0]
        version = output("dpkg-query", "-W", "-f=${Version}", package).strip()
        notice = Path("/usr/share/doc", name, "copyright")
        licence_text = notice.read_text(encoding="utf-8", errors="replace")
        declared = re.findall(r"^License:\s*(\S.*)$", licence_text, re.M)
        if not declared:
            declared = [f"See Ubuntu {name} copyright notice"]
        common = Path("/usr/share/common-licenses")
        supplements = [
            common / name
            for name in re.findall(r"/usr/share/common-licenses/([A-Za-z0-9.-]+)", licence_text)
        ]
        return inventory.record(
            name, version, labels(declared), [notice, *supplements], "Ubuntu dpkg"
        )

    frozen = CArchiveReader(str(bundle / "renderer")).open_embedded_archive("PYZ.pyz").toc
    wheel_files = {}
    for dist in metadata.distributions():
        sources = [path for path in dist.files or () if path.suffix == ".py" or ".so" in path.name]
        code = {".".join(path.with_suffix("").parts).removesuffix(".__init__") for path in sources}
        if code.intersection(frozen):
            inventory.wheel(dist)
        wheel_files.update((path.name, dist) for path in sources if ".so" in path.name)

    version = output("dpkg-query", "-W", "-f=${Version}", "python3.10").strip()
    python = inventory.record(
        "CPython",
        version,
        [{"license": {"id": "Python-2.0"}}],
        [
            Path("/usr/share/doc", package, "copyright")
            for package in (
                "python3.10",
                "libpython3.10-stdlib",
                "libpython3.10-minimal",
            )
        ],
        "Ubuntu dpkg",
    )
    inventory.files[python].add("_internal/base_library.zip")
    inventory.files[inventory.wheel(metadata.distribution("pyinstaller"))].add("renderer")
    inventory.fonts()

    native = [
        bundle / "renderer",
        *(
            path
            for path in (bundle / "_internal").rglob("*")
            if path.is_file() and ".so" in path.name
        ),
    ]
    for path in sorted(native):
        relative = path.relative_to(bundle).as_posix()
        info = output("readelf", "--file-header", "--version-info", str(path))
        architecture = {"aarch64": "AArch64", "x86_64": "Advanced Micro Devices X86-64"}[
            platform.machine()
        ]
        if architecture not in info:
            raise ValueError(f"{relative} is not a {platform.machine()} ELF")
        versions = set(GLIBC.findall(info))
        elf_versions[relative] = sorted(versions)
        if any(tuple(map(int, version.split("."))) > (2, 35) for version in versions):
            raise ValueError(f"{relative} requires glibc newer than 2.35")
        if path.name == "renderer":
            continue
        if path.name.startswith("libpython3.10.so") or "lib-dynload" in path.parts:
            ref = python
        elif path.name in wheel_files:
            ref = inventory.wheel(wheel_files[path.name])
        else:
            owners = set()
            for candidate in cache[path.name]:
                if digest(candidate) != digest(path):
                    continue
                for location in {str(candidate), str(candidate).removeprefix("/usr")}:
                    result = subprocess.run(
                        ["dpkg-query", "-S", location],
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    if result.returncode == 0:
                        owners.update(line.split(": ", 1)[0] for line in result.stdout.splitlines())
            if len(owners) != 1:
                raise ValueError(f"{relative} has no unique dpkg owner: {sorted(owners)}")
            ref = deb(owners.pop())
        inventory.files[ref].add(relative)

    count = inventory.write()
    evidence.write_text(json.dumps(elf_versions, indent=2) + "\n", encoding="utf-8")
    print(f"Inventoried {count} components and checked {len(elf_versions)} ELF files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("abi_report", type=Path)
    args = parser.parse_args()
    audit(args.bundle, args.abi_report)
