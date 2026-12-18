# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Qualified project-local WeasyPrint runtimes.

The artifact is downloaded directly from the official upstream release,
verified by its reviewed SHA-256 digest, and activated by ``RuntimeStore``.
Nothing here changes PATH, the registry, the active Python environment, or
the host's native-library installation.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from prodockit.pdf.runtime_config import ComponentPolicy
from prodockit.pdf.runtime_download import download_release_asset
from prodockit.pdf.runtime_prepare import (
    RuntimeEnvironment,
    RuntimeProviderUnavailableError,
)
from prodockit.pdf.runtime_store import ArtifactDescriptor, RuntimeStoreError

WEASYPRINT_VERSION = "70.0"
WEASYPRINT_ASSET_URL = (
    "https://github.com/Kozea/WeasyPrint/releases/download/"
    "v70.0/weasyprint-windows-onedir.zip"
)
WEASYPRINT_ASSET_SHA256 = (
    "ab1151f210b4e6bb7aa7a79e91a67e8ddb760094c107bfda55241b6aaefe7d53"
)
WEASYPRINT_ASSET_BYTES = 32_271_073
WEASYPRINT_EXECUTABLE = Path("onedir/weasyprint/weasyprint.exe")
WEASYPRINT_LICENCE = Path("LICENSE")
UNIX_EXECUTABLE = Path("weasyprint/weasyprint")
BUNDLE_MANIFEST = Path(__file__).with_name("weasyprint_bundles.json")

_WINDOWS_X64 = frozenset({"amd64", "x86_64"})
_PROBE_TIMEOUT = 120.0


def _download_official_artifact(url: str, destination: Path) -> None:
    download_release_asset(
        url,
        destination,
        expected_bytes=WEASYPRINT_ASSET_BYTES,
        label="WeasyPrint",
    )


def executable_in_runtime(runtime: Path) -> Path:
    relative = UNIX_EXECUTABLE if (runtime / UNIX_EXECUTABLE).is_file() else WEASYPRINT_EXECUTABLE
    executable = runtime / relative
    if not executable.is_file() or executable.is_symlink():
        raise RuntimeStoreError(
            f"prepared WeasyPrint runtime is missing {relative.as_posix()}"
        )
    return executable


def probe_runtime(
    runtime: Path,
    *,
    runner: Any = subprocess.run,
    render: bool = True,
) -> str:
    """Exercise the absolute CLI path and return its reported version."""

    executable = executable_in_runtime(runtime)
    try:
        version_result = runner(
            [str(executable), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeStoreError(f"could not start prepared WeasyPrint: {error}") from error
    version_output = "\n".join(
        part.strip()
        for part in (version_result.stdout, version_result.stderr)
        if part.strip()
    )
    if version_result.returncode or WEASYPRINT_VERSION not in version_output:
        raise RuntimeStoreError(
            "prepared WeasyPrint returned an unexpected version result: "
            + (version_output or f"exit status {version_result.returncode}")
        )
    if not render:
        return WEASYPRINT_VERSION

    with tempfile.TemporaryDirectory(prefix="prodockit-weasyprint-probe-") as temporary:
        directory = Path(temporary)
        source = directory / "probe.html"
        output = directory / "probe.pdf"
        source.write_text(
            "<!doctype html><meta charset='utf-8'><p>PDF runtime test</p>",
            encoding="utf-8",
        )
        try:
            rendered = runner(
                [str(executable), "--quiet", str(source), str(output)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_PROBE_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeStoreError(f"prepared WeasyPrint render failed: {error}") from error
        if rendered.returncode:
            detail = "\n".join(
                part.strip() for part in (rendered.stdout, rendered.stderr) if part.strip()
            )
            raise RuntimeStoreError(
                "prepared WeasyPrint render failed: "
                + (detail or f"exit status {rendered.returncode}")
            )
        try:
            valid_pdf = output.read_bytes().startswith(b"%PDF")
        except OSError:
            valid_pdf = False
        if not valid_pdf:
            raise RuntimeStoreError("prepared WeasyPrint did not produce a PDF")
    return WEASYPRINT_VERSION


class WindowsWeasyPrintProvider:
    """Resolve and verify the official Windows x64 onedir release."""

    def resolve(
        self, policy: ComponentPolicy, environment: RuntimeEnvironment
    ) -> ArtifactDescriptor:
        if environment.system != "windows" or environment.architecture not in _WINDOWS_X64:
            raise RuntimeProviderUnavailableError(
                "the project-local WeasyPrint runtime supports Windows x64 only; "
                f"this host is {environment.system} {environment.architecture}"
            )
        if policy.version not in {"supported", WEASYPRINT_VERSION}:
            raise RuntimeProviderUnavailableError(
                f"this release supports WeasyPrint {WEASYPRINT_VERSION}; "
                f"pdk-pdf.toml requests {policy.version}"
            )
        return ArtifactDescriptor(
            component="weasyprint",
            version=WEASYPRINT_VERSION,
            source_url=WEASYPRINT_ASSET_URL,
            sha256=WEASYPRINT_ASSET_SHA256,
            licence="BSD-3-Clause",
            provenance="official Kozea/WeasyPrint v70.0 Windows onedir release",
            platform=environment.system,
            architecture=environment.architecture,
            environment_identity=environment.identity,
            archive_format="zip",
            expected_paths=(
                WEASYPRINT_EXECUTABLE.as_posix(),
                WEASYPRINT_LICENCE.as_posix(),
            ),
        )

    def acquire(self, descriptor: ArtifactDescriptor, destination: Path) -> None:
        if descriptor.source_url != WEASYPRINT_ASSET_URL:
            raise RuntimeStoreError("refusing an unreviewed WeasyPrint artifact")
        _download_official_artifact(descriptor.source_url, destination)

    def probe(self, descriptor: ArtifactDescriptor, runtime: Path) -> None:
        if descriptor.version != WEASYPRINT_VERSION:
            raise RuntimeStoreError("refusing to probe an unsupported WeasyPrint runtime")
        probe_runtime(runtime)


class UnixWeasyPrintProvider:
    """Use a qualified release bundle selected by the wheel's reviewed manifest."""

    def __init__(self, system: str, architecture: str, sha256: str, size: int, url: str):
        self.system = system
        self.architecture = architecture
        self.sha256 = sha256
        self.size = size
        self.url = url

    def resolve(
        self, policy: ComponentPolicy, environment: RuntimeEnvironment
    ) -> ArtifactDescriptor:
        if policy.version not in {"supported", WEASYPRINT_VERSION}:
            raise RuntimeProviderUnavailableError(
                f"this release supports WeasyPrint {WEASYPRINT_VERSION}; "
                f"pdk-pdf.toml requests {policy.version}"
            )
        if _unix_key(environment) != f"{self.system}-{self.architecture}":
            raise RuntimeProviderUnavailableError("WeasyPrint bundle is for a different platform")
        return ArtifactDescriptor(
            component="weasyprint",
            version=WEASYPRINT_VERSION,
            source_url=self.url,
            sha256=self.sha256,
            licence="BSD-3-Clause and bundled dependency licences",
            provenance="Prodockit standalone WeasyPrint release bundle",
            platform=environment.system,
            architecture=environment.architecture,
            environment_identity=environment.identity,
            archive_format="tar",
            expected_paths=(UNIX_EXECUTABLE.as_posix(), "weasyprint/inventory.json"),
        )

    def acquire(self, descriptor: ArtifactDescriptor, destination: Path) -> None:
        if descriptor.source_url != self.url or descriptor.sha256 != self.sha256:
            raise RuntimeStoreError("refusing an unreviewed WeasyPrint bundle")
        download_release_asset(self.url, destination, expected_bytes=self.size, label="WeasyPrint")

    def probe(self, descriptor: ArtifactDescriptor, runtime: Path) -> None:
        probe_runtime(runtime)


def _unix_key(environment: RuntimeEnvironment) -> str:
    architecture = {"aarch64": "arm64", "amd64": "x86_64"}.get(
        environment.architecture, environment.architecture
    )
    return f"{environment.system}-{architecture}"


def _supports_unix_bundle(environment: RuntimeEnvironment, minimum: Version) -> bool:
    if environment.native_abi_version is None:
        return False
    try:
        return Version(environment.native_abi_version) >= minimum
    except InvalidVersion:
        return False


def unix_weasyprint_provider(environment: RuntimeEnvironment) -> UnixWeasyPrintProvider | None:
    """Look up the bundle shipped for this platform by the current release."""
    if environment.system not in {"linux", "darwin"} or not BUNDLE_MANIFEST.is_file():
        return None
    try:
        key = _unix_key(environment)
        asset = json.loads(BUNDLE_MANIFEST.read_text(encoding="utf-8")).get(key)
        if asset is None:
            return None
        system, architecture = key.split("-", 1)
        minimum = Version(asset["minimum_glibc" if system == "linux" else "minimum_macos"])
        if not _supports_unix_bundle(environment, minimum):
            return None
        url = asset["url"]
        if not url.startswith("https://github.com/buckwem/prodockit-extensions/releases/download/"):
            raise ValueError("expected a Prodockit release URL")
        return UnixWeasyPrintProvider(
            system, architecture, asset["sha256"], int(asset["size"]), url
        )
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        raise RuntimeProviderUnavailableError(
            f"invalid WeasyPrint bundle manifest: {error}"
        ) from error


__all__ = [
    "WEASYPRINT_ASSET_BYTES",
    "WEASYPRINT_ASSET_SHA256",
    "WEASYPRINT_ASSET_URL",
    "WEASYPRINT_EXECUTABLE",
    "WEASYPRINT_VERSION",
    "WindowsWeasyPrintProvider",
    "executable_in_runtime",
    "probe_runtime",
]
