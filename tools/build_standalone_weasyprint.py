#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Build a standalone WeasyPrint prototype on a prepared Linux or macOS host.

Run in a build environment with WeasyPrint 70.0, PyInstaller 6.22.3 and the
target platform's native libraries. Pass those libraries with --library-dir
and the reviewed fonts and their notices with --fonts-dir. Build on the oldest
OS baseline being targeted.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

WEASYPRINT_VERSION = "70.0"
PYINSTALLER_VERSION = "6.22.3"
LIBRARIES = {
    "Darwin": (
        "libgobject-2.0.0.dylib",
        "libpango-1.0.dylib",
        "libpangoft2-1.0.dylib",
        "libharfbuzz.0.dylib",
        "libharfbuzz-subset.0.dylib",
        "libfontconfig.1.dylib",
    ),
    "Linux": (
        "libgobject-2.0.so.0",
        "libpango-1.0.so.0",
        "libpangoft2-1.0.so.0",
        "libharfbuzz.so.0",
        "libfontconfig.so.1",
    ),
}
LAUNCHER = """#!/bin/sh
set -eu
bundle=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
{library_environment}
export FONTCONFIG_FILE="$bundle/fonts.conf"
export XDG_DATA_HOME="$bundle"
exec "$bundle/renderer" "$@"
"""


FONTCONFIG = """<?xml version="1.0"?>
<fontconfig>
  <dir prefix="xdg">fonts</dir>
  <cachedir prefix="xdg">fontconfig</cachedir>
</fontconfig>
"""


def build(
    library_dir: Path,
    fonts_dir: Path,
    inventory_path: Path,
    destination: Path,
    analysis_dir: Path | None = None,
) -> None:
    system = platform.system()
    libraries = [library_dir / name for name in LIBRARIES[system]]
    # WeasyPrint uses fontTools when HarfBuzz Subset is unavailable.
    subset = library_dir / "libharfbuzz-subset.so.0"
    if system == "Linux" and subset.is_file():
        libraries.append(subset)
    for package, version in (
        ("weasyprint", WEASYPRINT_VERSION),
        ("pyinstaller", PYINSTALLER_VERSION),
    ):
        if importlib.metadata.version(package) != version:
            raise ValueError(f"install {package}=={version} in the build environment")
    missing = [str(path) for path in libraries if not path.is_file()]
    if missing:
        raise ValueError("missing build libraries: " + ", ".join(missing))
    if not any(fonts_dir.glob("*.ttf")):
        raise ValueError(f"no TrueType fonts found in {fonts_dir}")
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    if not isinstance(inventory, list) or not inventory:
        raise ValueError("provide a reviewed CycloneDX component inventory for the bundle")
    if destination.exists():
        raise FileExistsError(destination)

    with tempfile.TemporaryDirectory(prefix="pdk-weasyprint-") as directory:
        work = Path(directory)
        entry = work / "cli.py"
        entry.write_text("from weasyprint.__main__ import main\nmain()\n", encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onedir",
            "--name",
            "renderer",
            "--collect-all",
            "weasyprint",
            "--collect-all",
            "pyphen",
        ]
        for path in libraries:
            command.extend(("--add-binary", f"{path}:."))
        environment = dict(os.environ)
        library_variable = "DYLD_FALLBACK_LIBRARY_PATH" if system == "Darwin" else "LD_LIBRARY_PATH"
        environment[library_variable] = str(library_dir)
        subprocess.run([*command, str(entry)], cwd=work, env=environment, check=True)

        if analysis_dir is not None:
            analysis_dir.mkdir()
            for name in ("COLLECT-00.toc", "PYZ-00.toc"):
                shutil.copyfile(work / "build" / "renderer" / name, analysis_dir / name)

        bundle = work / "dist" / "renderer"
        shutil.copytree(fonts_dir, bundle / "fonts", ignore=shutil.ignore_patterns("._*"))
        shutil.copyfile(inventory_path, bundle / "inventory.json")
        (bundle / "fonts.conf").write_text(FONTCONFIG, encoding="utf-8")
        launcher = bundle / "weasyprint"
        launcher.write_text(
            LAUNCHER.format(library_environment=f'export {library_variable}="$bundle/_internal"'),
            encoding="utf-8",
        )
        launcher.chmod(0o755)

        # The runtime cache accepts regular files and directories. Materialise
        # the aliases PyInstaller created before distributing the archive.
        with tarfile.open(destination, mode="x:gz", dereference=True) as archive:
            archive.add(bundle, arcname="weasyprint")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library-dir", type=Path, required=True)
    parser.add_argument("--fonts-dir", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--analysis-dir", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    if platform.system() not in LIBRARIES:
        parser.error("the standalone prototype builds on Linux or macOS")
    build(
        args.library_dir.resolve(),
        args.fonts_dir.resolve(),
        args.inventory.resolve(),
        args.archive.resolve(),
        args.analysis_dir,
    )


if __name__ == "__main__":
    main()
