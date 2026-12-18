#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Exercise the normal CLI with an unpublished archive supplied by CI."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
from pathlib import Path

from prodockit.cli import main
from prodockit.pdf.runtime_store import RuntimeStoreError
from prodockit.pdf.weasyprint_runtime import BUNDLE_MANIFEST, UnixWeasyPrintProvider

CANDIDATE_ROOT = (
    "https://github.com/buckwem/prodockit-extensions/releases/download/weasyprint-prototype/"
)
TARGETS = {
    ("Linux", "aarch64"): ("linux-arm64", "minimum_glibc", "2.35", "linux-arm64-glibc-2.35"),
    ("Linux", "x86_64"): ("linux-x86_64", "minimum_glibc", "2.35", "linux-x86_64-glibc-2.35"),
    ("Darwin", "arm64"): ("darwin-arm64", "minimum_macos", "15.0", "macos-15-arm64"),
}


def archive_metadata(path: Path) -> dict[str, str | int]:
    _, minimum, version, target = TARGETS[platform.system(), platform.machine()]
    expected_name = f"weasyprint-70.0-{target}.tar.gz"
    if path.name != expected_name:
        raise ValueError(f"expected {expected_name} for this test runner")
    return {
        minimum: version,
        "url": f"{CANDIDATE_ROOT}{expected_name}",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size": path.stat().st_size,
    }


def install_candidate_manifest(path: Path) -> None:
    manifest = json.loads(BUNDLE_MANIFEST.read_text(encoding="utf-8"))
    manifest[TARGETS[platform.system(), platform.machine()][0]] = archive_metadata(path)
    BUNDLE_MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def candidate_cli(path: Path) -> None:
    record = archive_metadata(path)
    acquire_release = UnixWeasyPrintProvider.acquire

    def acquire(self, descriptor, destination):
        if descriptor.source_url != record["url"]:
            acquire_release(self, descriptor, destination)
            return
        if descriptor.sha256 != record["sha256"] or self.size != record["size"]:
            raise RuntimeStoreError("the prototype does not match its installed manifest")
        shutil.copyfile(path, destination)

    UnixWeasyPrintProvider.acquire = acquire
    main()


if __name__ == "__main__":
    archive = Path(os.environ["PDK_WEASYPRINT_CANDIDATE"])
    if sys.argv[1:] == ["--install-candidate-manifest"]:
        install_candidate_manifest(archive)
    else:
        candidate_cli(archive)
