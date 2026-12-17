#!/usr/bin/env python3
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Exercise the normal CLI with an unpublished archive supplied by CI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from prodockit.cli import main
from prodockit.pdf.runtime_store import RuntimeStoreError
from prodockit.pdf.weasyprint_runtime import BUNDLE_MANIFEST, UnixWeasyPrintProvider

CANDIDATE_URL = (
    "https://github.com/buckwem/prodockit-extensions/releases/download/"
    "weasyprint-prototype/weasyprint-70.0-linux-arm64-glibc-2.35.tar.gz"
)


def archive_metadata(path: Path) -> dict[str, str | int]:
    return {
        "minimum_glibc": "2.35",
        "url": CANDIDATE_URL,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size": path.stat().st_size,
    }


def install_candidate_manifest(path: Path) -> None:
    manifest = json.loads(BUNDLE_MANIFEST.read_text(encoding="utf-8"))
    manifest["linux-arm64"] = archive_metadata(path)
    BUNDLE_MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def candidate_cli(path: Path) -> None:
    record = archive_metadata(path)
    acquire_release = UnixWeasyPrintProvider.acquire

    def acquire(self, descriptor, destination):
        if descriptor.source_url != CANDIDATE_URL:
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
