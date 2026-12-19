# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Release-owned Node.js runtime for the bundled MathJax adapter."""

from __future__ import annotations

import subprocess
from pathlib import Path

from prodockit.pdf.runtime_download import download_release_asset
from prodockit.pdf.runtime_prepare import RuntimeEnvironment, RuntimeProviderUnavailableError
from prodockit.pdf.runtime_store import ArtifactDescriptor, RuntimeStore, RuntimeStoreError

NODE_VERSION = "22.23.5"
_ASSETS = {
    ("darwin", "arm64"): (
        25_919_840,
        "d0c68c321161bb2c6483efea9a343010dea8e5e7f60d73c6a7eba140016d662f",
    ),
    ("darwin", "x64"): (
        27_448_564,
        "d68bf234a07781141dfca61ae4461c24560f70bd53223d76a41529eb02e8554e",
    ),
    ("linux", "arm64"): (
        30_222_232,
        "2babb9eb5264860d540849f4b064a6fbdebcdc323657d9d382ce23d313fd5e09",
    ),
    ("linux", "x64"): (
        31_062_912,
        "cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8",
    ),
    ("win", "arm64"): (
        31_342_409,
        "c1856817f611738c77534efbff8a5a17990593eab24046bc8d2c23a77a160d13",
    ),
    ("win", "x64"): (
        35_630_346,
        "4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3",
    ),
}


def _asset(environment: RuntimeEnvironment) -> tuple[ArtifactDescriptor, int]:
    system = "win" if environment.system == "windows" else environment.system
    architecture = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(
        environment.architecture, environment.architecture
    )
    try:
        size, sha256 = _ASSETS[system, architecture]
    except KeyError as error:
        raise RuntimeProviderUnavailableError(
            f"managed Node.js is unavailable for {environment.system} {environment.architecture}"
        ) from error

    directory = f"node-v{NODE_VERSION}-{system}-{architecture}"
    windows = system == "win"
    extension = "zip" if windows else "tar.xz"
    binary = "node.exe" if windows else "bin/node"
    return ArtifactDescriptor(
        component="node",
        version=NODE_VERSION,
        source_url=f"https://nodejs.org/dist/v{NODE_VERSION}/{directory}.{extension}",
        sha256=sha256,
        licence="MIT",
        provenance=f"official Node.js v{NODE_VERSION} distribution",
        platform=environment.system,
        architecture=environment.architecture,
        environment_identity=environment.identity,
        archive_format="zip" if windows else "tar",
        expected_paths=(f"{directory}/{binary}", f"{directory}/LICENSE"),
        ignored_link_paths=()
        if windows
        else tuple(f"{directory}/bin/{name}" for name in ("corepack", "npm", "npx")),
    ), size


def _probe(executable: Path) -> None:
    try:
        result = subprocess.run(
            [str(executable), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeStoreError(f"could not run managed Node.js: {error}") from error
    if result.stdout.strip() != f"v{NODE_VERSION}":
        raise RuntimeStoreError("managed Node.js returned an unexpected version")


def prepare_node(store: RuntimeStore, environment: RuntimeEnvironment) -> Path:
    """Prepare the pinned runtime and return the absolute executable path."""
    descriptor, size = _asset(environment)
    binary = descriptor.expected_paths[0]
    result = store.prepare(
        descriptor,
        acquire=lambda destination: download_release_asset(
            descriptor.source_url, destination, expected_bytes=size, label="Node.js"
        ),
        probe=lambda runtime: _probe(runtime / binary),
    )
    return (result.path / binary).resolve()


def cached_node(store: RuntimeStore, environment: RuntimeEnvironment) -> Path | None:
    """Find the matching prepared Node without downloading anything."""
    descriptor, _ = _asset(environment)
    result = store.active_for(descriptor)
    return (result.path / descriptor.expected_paths[0]).resolve() if result else None
