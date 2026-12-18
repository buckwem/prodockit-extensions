# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

from __future__ import annotations

import ssl
from pathlib import Path
from types import SimpleNamespace
from urllib.request import HTTPSHandler, Request

import pytest

from prodockit.pdf import runtime_download
from prodockit.pdf.runtime_store import RuntimeStoreError


def test_download_rejects_unapproved_hosts_before_opening(tmp_path: Path) -> None:
    with pytest.raises(RuntimeStoreError, match="unapproved"):
        runtime_download.download_release_asset(
            "https://example.invalid/tool.zip",
            tmp_path / "tool.zip",
            expected_bytes=1,
            label="fixture",
        )


@pytest.mark.parametrize(
    "url",
    [
        "https://codeload.github.com/mathjax/MathJax/zip/commit",
        "https://files.pythonhosted.org/packages/example.whl",
    ],
)
def test_download_accepts_reviewed_distribution_hosts(url: str) -> None:
    runtime_download.validate_release_url(url)


def test_download_enforces_declared_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Response:
        def __init__(self) -> None:
            self.headers = {"Content-Length": "3"}

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def geturl(self) -> str:
            return "https://github.com/example/tool.zip"

        def read(self, _size: int) -> bytes:
            return b""

    monkeypatch.setattr(runtime_download, "_open_download", lambda *_args: Response())
    monkeypatch.setattr(runtime_download, "_DOWNLOAD_ATTEMPTS", 1)

    with pytest.raises(RuntimeStoreError, match="size changed"):
        runtime_download.download_release_asset(
            "https://github.com/example/tool.zip",
            tmp_path / "tool.zip",
            expected_bytes=4,
            label="fixture",
        )


@pytest.mark.parametrize("system", ["win32", "linux"])
def test_download_uses_native_tls_only_on_windows(
    system: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    handlers = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    request = Request("https://codeload.github.com/mathjax/MathJax/zip/commit")
    response = object()

    def open_request(actual_request: Request, *, timeout: float) -> object:
        assert actual_request is request
        assert timeout == 45.0
        return response

    def build_opener(*selected_handlers: object) -> SimpleNamespace:
        handlers.extend(selected_handlers)
        return SimpleNamespace(open=open_request)

    def import_truststore(name: str) -> SimpleNamespace:
        assert system == "win32" and name == "truststore"
        return SimpleNamespace(SSLContext=make_context)

    def make_context(protocol: int) -> ssl.SSLContext:
        assert protocol == ssl.PROTOCOL_TLS_CLIENT
        return context

    monkeypatch.setattr(runtime_download, "sys", SimpleNamespace(platform=system))
    monkeypatch.setattr(runtime_download, "import_module", import_truststore)
    monkeypatch.setattr(runtime_download.urllib.request, "build_opener", build_opener)

    assert runtime_download._open_download(request, 45.0) is response
    redirect = handlers[0]
    assert isinstance(redirect, runtime_download._TrustedRedirectHandler)
    with pytest.raises(RuntimeStoreError, match="unapproved"):
        redirect.redirect_request(request, None, 302, "", {}, "https://example.invalid/file")
    if system == "win32":
        handler = handlers[1]
        assert isinstance(handler, HTTPSHandler)
        assert handler._context is context
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    else:
        assert len(handlers) == 1
