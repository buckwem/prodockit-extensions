#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Trace a standalone renderer built with Ubuntu packages and Python wheels."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

NOTICE = re.compile(r"licen[cs]e|copying|notice|copyright", re.I)
GLIBC = re.compile(r"\bGLIBC_(\d+\.\d+(?:\.\d+)?)\b")


def output(*command: str) -> str:
    return subprocess.check_output(command, text=True)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit(bundle: Path, evidence: Path) -> None:
    components = {}
    files = defaultdict(set)
    elf_versions = {}
    cache = defaultdict(set)
    for line in output("ldconfig", "-p").splitlines():
        if " => " in line:
            soname, location = line.strip().split(" => ")
            native = Path(location).resolve()
            cache[soname.split()[0]].add(native)
            cache[native.name].add(native)

    def record(name, version, licences, notices, provenance):
        ref = f"{provenance}:{name}@{version}"
        if ref not in components:
            notices = sorted({path for path in notices if path.is_file()})
            if not notices or not licences:
                raise ValueError(f"{name} {version} has incomplete licence evidence")
            target = bundle / "licences" / re.sub(r"[^a-zA-Z0-9_.-]", "-", ref)
            target.mkdir(parents=True)
            properties = [{"name": "prodockit:inventory-source", "value": provenance}]
            for index, source in enumerate(notices, 1):
                copied = target / f"{index:02d}-{source.name}"
                shutil.copyfile(source, copied)
                properties.append(
                    {
                        "name": "prodockit:licence-notice",
                        "value": copied.relative_to(bundle).as_posix(),
                    }
                )
            components[ref] = {
                "type": "library",
                "name": name,
                "version": version,
                "bom-ref": ref,
                "licenses": licences,
                "properties": properties,
            }
        return ref

    def labels(names):
        return [{"license": {"name": name}} for name in dict.fromkeys(names) if name]

    def wheel(dist):
        name = dist.metadata["Name"]
        declared = dist.metadata.get("License-Expression")
        if name.casefold() == "pyinstaller":
            declared = "(GPL-2.0-or-later WITH Bootloader-exception) AND Apache-2.0"
        classifiers = (
            label.rsplit(" :: ", 1)[-1]
            for label in dist.metadata.get_all("Classifier", [])
            if label.startswith("License ::") and label != "License :: OSI Approved"
        )
        licences = [{"expression": declared}] if declared else labels(classifiers)
        licences = licences or labels([dist.metadata.get("License", "").strip()])
        notices = [
            Path(dist.locate_file(path)) for path in dist.files or () if NOTICE.search(path.name)
        ]
        return record(name, dist.version, licences, notices, "PyPI wheel")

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
        return record(name, version, labels(declared), [notice, *supplements], "Ubuntu dpkg")

    frozen = CArchiveReader(str(bundle / "renderer")).open_embedded_archive("PYZ.pyz").toc
    wheel_files = {}
    for dist in metadata.distributions():
        sources = [path for path in dist.files or () if path.suffix == ".py" or ".so" in path.name]
        code = {".".join(path.with_suffix("").parts).removesuffix(".__init__") for path in sources}
        if code.intersection(frozen):
            wheel(dist)
        wheel_files.update((path.name, dist) for path in sources if ".so" in path.name)

    version = output("dpkg-query", "-W", "-f=${Version}", "python3.10").strip()
    python = record(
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
    files[python].add("_internal/base_library.zip")
    files[wheel(metadata.distribution("pyinstaller"))].add("renderer")
    for name, version in (("Inter", "4.1"), ("JetBrainsMono", "2.304")):
        font = record(
            name,
            version,
            [{"license": {"id": "OFL-1.1"}}],
            [bundle / "fonts" / f"{name}-OFL.txt"],
            "Prodockit managed fonts",
        )
        files[font].update(
            path.relative_to(bundle).as_posix() for path in (bundle / "fonts").glob(f"{name}*.ttf")
        )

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
        if "AArch64" not in info:
            raise ValueError(f"{relative} is not an AArch64 ELF")
        versions = set(GLIBC.findall(info))
        elf_versions[relative] = sorted(versions)
        if any(tuple(map(int, version.split("."))) > (2, 35) for version in versions):
            raise ValueError(f"{relative} requires glibc newer than 2.35")
        if path.name == "renderer":
            continue
        if path.name.startswith("libpython3.10.so") or "lib-dynload" in path.parts:
            ref = python
        elif path.name in wheel_files:
            ref = wheel(wheel_files[path.name])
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
        files[ref].add(relative)

    for ref, paths in files.items():
        components[ref]["evidence"] = {
            "occurrences": [{"location": path} for path in sorted(paths)]
        }
        components[ref]["properties"].extend(
            {"name": "prodockit:file-sha256", "value": f"{path} {digest(bundle / path)}"}
            for path in sorted(paths)
        )
    inventory = [components[ref] for ref in sorted(components)]
    (bundle / "inventory.json").write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
    evidence.write_text(json.dumps(elf_versions, indent=2) + "\n", encoding="utf-8")
    print(
        f"Inventoried {len(inventory)} components and checked {len(elf_versions)} AArch64 ELF files"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("abi_report", type=Path)
    args = parser.parse_args()
    audit(args.bundle, args.abi_report)
