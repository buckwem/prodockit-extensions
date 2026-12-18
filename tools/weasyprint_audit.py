#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Write the component evidence shared by the standalone renderer audits."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

NOTICE = re.compile(r"licen[cs]e|copying|notice|copyright", re.I)


def output(*command: str) -> str:
    return subprocess.check_output(command, text=True)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def labels(names):
    return [{"license": {"name": name}} for name in dict.fromkeys(names) if name]


class BundleInventory:
    def __init__(self, bundle: Path):
        self.bundle = bundle
        self.components = {}
        self.files = defaultdict(set)

    def record(self, name, version, licences, notices, provenance):
        ref = f"{provenance}:{name}@{version}"
        if ref not in self.components:
            notices = sorted({path for path in notices if path.is_file()})
            if not notices or not licences:
                raise ValueError(f"{name} {version} has incomplete licence evidence")
            target = self.bundle / "licences" / re.sub(r"[^a-zA-Z0-9_.-]", "-", ref)
            target.mkdir(parents=True)
            properties = [{"name": "prodockit:inventory-source", "value": provenance}]
            for index, source in enumerate(notices, 1):
                copied = target / f"{index:02d}-{source.name}"
                shutil.copyfile(source, copied)
                properties.append(
                    {
                        "name": "prodockit:licence-notice",
                        "value": copied.relative_to(self.bundle).as_posix(),
                    }
                )
            self.components[ref] = {
                "type": "library",
                "name": name,
                "version": version,
                "bom-ref": ref,
                "licenses": licences,
                "properties": properties,
            }
        return ref

    def wheel(self, dist):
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
            Path(dist.locate_file(path))
            for path in dist.files or ()
            if "licenses" in path.parts or NOTICE.search(path.name)
        ]
        return self.record(name, dist.version, licences, notices, "PyPI wheel")

    def fonts(self) -> None:
        for name, version in (("Inter", "4.1"), ("JetBrainsMono", "2.304")):
            font = self.record(
                name,
                version,
                [{"license": {"id": "OFL-1.1"}}],
                [self.bundle / "fonts" / f"{name}-OFL.txt"],
                "Prodockit managed fonts",
            )
            self.files[font].update(
                path.relative_to(self.bundle).as_posix()
                for path in (self.bundle / "fonts").glob(f"{name}*.ttf")
            )

    def write(self) -> int:
        for ref, paths in self.files.items():
            self.components[ref]["evidence"] = {
                "occurrences": [{"location": path} for path in sorted(paths)]
            }
            self.components[ref]["properties"].extend(
                {"name": "prodockit:file-sha256", "value": f"{path} {digest(self.bundle / path)}"}
                for path in sorted(paths)
            )
        inventory = [self.components[ref] for ref in sorted(self.components)]
        (self.bundle / "inventory.json").write_text(
            json.dumps(inventory, indent=2) + "\n", encoding="utf-8"
        )
        return len(inventory)
