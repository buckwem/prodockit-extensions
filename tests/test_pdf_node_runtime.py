# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

from __future__ import annotations

import hashlib
import shutil
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from prodockit.pdf import node_runtime
from prodockit.pdf.runtime_prepare import RuntimeEnvironment
from prodockit.pdf.runtime_store import RuntimeStore, RuntimeStoreError


def test_managed_node_verifies_download_and_reuses_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = RuntimeEnvironment("windows", "amd64", "cpython", "3.12")
    descriptor, _ = node_runtime._asset(environment)
    binary, licence = descriptor.expected_paths
    archive = tmp_path / "node.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(binary, "fixture executable")
        output.writestr(licence, "fixture licence")
    payload = archive.read_bytes()
    sha256 = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(
        node_runtime, "_asset", lambda _env: (replace(descriptor, sha256=sha256), len(payload))
    )
    probes = []
    monkeypatch.setattr(node_runtime, "_probe", probes.append)

    def corrupt_download(_url: str, destination: Path, **_kwargs: object) -> None:
        destination.write_bytes(b"corrupt")

    store = RuntimeStore(tmp_path)
    monkeypatch.setattr(node_runtime, "download_release_asset", corrupt_download)
    with pytest.raises(RuntimeStoreError, match="SHA-256"):
        node_runtime.prepare_node(store, environment)
    assert node_runtime.cached_node(store, environment) is None
    assert probes == []

    def download(_url: str, destination: Path, **_kwargs: object) -> None:
        shutil.copyfile(archive, destination)

    monkeypatch.setattr(node_runtime, "download_release_asset", download)
    executable = node_runtime.prepare_node(store, environment)
    assert executable == node_runtime.cached_node(store, environment)
    assert executable.is_absolute()
    assert executable.read_text() == "fixture executable"
    assert len(probes) == 1

    def offline(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a healthy Node cache must not download again")

    monkeypatch.setattr(node_runtime, "download_release_asset", offline)
    assert node_runtime.prepare_node(store, environment) == executable
