# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Project requirements and active environment checks used by Adopt."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from prodockit import toolchain
from prodockit.pins import TESTED_VERSIONS


def test_cleanup_uncertainty_is_reported_without_retry(tmp_path, monkeypatch):
    calls = []

    def installer(*args, **kwargs):
        calls.append(args)
        raise toolchain.InstallerCleanupError("cleanup unverified; no automatic retry")

    monkeypatch.setattr(toolchain, "run_installer", installer)
    with pytest.raises(toolchain.ToolchainError, match="cleanup unverified"):
        toolchain._run_resilient(("pip", "install"), root=tmp_path, reporter=None, offline=False)
    assert len(calls) == 1


def test_dependency_graph_detects_missing_nested_package_and_ignores_unused_extra(monkeypatch):
    graph = {
        "weasyprint": ["cssselect2>=0.8", "unused; extra == 'test'"],
        "cssselect2": ["tinycss2>=1"],
    }
    monkeypatch.setattr(
        toolchain.importlib.metadata,
        "distribution",
        lambda name: SimpleNamespace(requires=graph[name]),
    )

    def version(name):
        if name == "tinycss2":
            raise toolchain.importlib.metadata.PackageNotFoundError(name)
        return "1.0"

    monkeypatch.setattr(toolchain.importlib.metadata, "version", version)
    assert toolchain.dependency_repairs(("weasyprint",)) == ("weasyprint",)
    graph["cssselect2"] = []
    assert toolchain.dependency_repairs(("weasyprint",)) == ()


def test_dependency_graph_checks_explicit_constraints_on_transitive_packages(monkeypatch):
    graph = {"zensical": ["markdown>=3"], "markdown": []}
    monkeypatch.setattr(
        toolchain.importlib.metadata,
        "distribution",
        lambda name: SimpleNamespace(requires=graph[name]),
    )
    monkeypatch.setattr(toolchain.importlib.metadata, "version", lambda name: "3.11")

    assert toolchain.dependency_repairs(("zensical",)) == ()
    assert toolchain.dependency_repairs(
        ("zensical",), constraints={"markdown": [toolchain.Requirement("Markdown<3.11")]}
    ) == ("zensical",)


def test_matching_version_with_broken_dependencies_gets_resolving_repair(tmp_path, monkeypatch):
    _supported(monkeypatch)
    monkeypatch.setattr(toolchain, "dependency_repairs", lambda packages, **_kwargs: ("zensical",))
    planned = toolchain.plan(tmp_path)
    assert any(
        action.package == "zensical" and action.action == "repair" for action in planned.actions
    )
    command = next(command for command in planned.commands if "pip" in command)
    assert "--no-deps" not in command
    assert "zensical" in command


def _supported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(toolchain, "installed_python_version", lambda: TESTED_VERSIONS["python"])
    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda package: TESTED_VERSIONS[package],
    )


def test_python_mismatch_blocks_before_inventory_or_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "requirements.txt").write_text("untouched\n", encoding="utf-8")
    monkeypatch.setattr(toolchain, "installed_python_version", lambda: "3.13")
    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda _package: pytest.fail("packages must not be inventoried after Python blocks"),
    )

    planned = toolchain.plan(tmp_path)

    assert "Python 3.13 is supported for Prodockit package use" in planned.blocked
    assert "full Adopt toolchain integration is qualified on Python 3.14" in planned.blocked
    assert "Python 3.14 virtual environment" in planned.blocked
    assert planned.commands == ()
    assert (tmp_path / "requirements.txt").read_text(encoding="utf-8") == "untouched\n"


@pytest.mark.parametrize(
    ("version", "limited"),
    (
        ("3.9", False),
        ("3.10", False),
        ("3.11", True),
        ("3.12", True),
        ("3.13", True),
        ("3.14", False),
        ("3.15", False),
        ("invalid", False),
    ),
)
def test_limited_python_versions(version: str, limited: bool) -> None:
    assert toolchain.is_limited_test_python(version) is limited


@pytest.mark.parametrize(
    ("installed", "expected"),
    (("0.0.1", "resolve"), ("999.0.0", "resolve"), (None, "install")),
)
def test_plan_resolves_explicit_project_constraints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    installed: str | None,
    expected: str,
) -> None:
    _supported(monkeypatch)
    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda package: installed if package == "zensical" else TESTED_VERSIONS[package],
    )

    requirements = tmp_path / "requirements.txt"
    requirements.write_text("zensical>=0.1,<1\nprodockit\n", encoding="utf-8")

    planned = toolchain.plan(tmp_path)

    action = next(item for item in planned.actions if item.package == "zensical")
    assert action.action == expected
    assert expected in planned.detail
    assert planned.commands[0][-2:] == ("-r", str(requirements))


def test_pip_plan_uses_cache_friendly_retries_and_an_explicit_mirror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(toolchain.PYPI_MIRROR_ENV, "https://mirror.example/simple")

    command = toolchain.pip_install_command(("zensical",))

    assert command[0] == toolchain.sys.executable
    assert command[command.index("--retries") + 1] == "5"
    assert command[command.index("--timeout") + 1] == "30"
    assert "--prefer-binary" in command
    assert command[command.index("--extra-index-url") + 1] == "https://mirror.example/simple"
    assert command[-1] == f"zensical=={TESTED_VERSIONS['zensical']}"


def test_offline_pip_plan_requires_only_the_configured_wheelhouse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(toolchain.WHEELHOUSE_ENV, "/cache/wheels")

    command = toolchain.pip_install_command(("markdown",), offline=True)

    assert "--no-index" in command
    assert command[command.index("--find-links") + 1] == "/cache/wheels"
    assert "--extra-index-url" not in command


def test_plan_does_not_manage_installed_pdf_only_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _supported(monkeypatch)
    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda package: TESTED_VERSIONS[package],
    )

    planned = toolchain.plan(tmp_path)

    assert all("weasyprint" not in argument for command in planned.commands for argument in command)
    assert all(action.package != "weasyprint" for action in planned.actions)


def test_plan_does_not_install_missing_pdf_only_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _supported(monkeypatch)
    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda package: TESTED_VERSIONS[package],
    )

    planned = toolchain.plan(tmp_path)

    assert all("weasyprint" not in argument for command in planned.commands for argument in command)
    assert all(action.package != "weasyprint" for action in planned.actions)


def test_declarations_preserve_constraints_extras_and_unrelated_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _supported(monkeypatch)
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "sphinx==8.0\nprodockit[index]>=0.1  # keep extras\nzensical~=0.0.1\n",
        encoding="utf-8",
    )
    pdf_requirements = tmp_path / "pdf-requirements.txt"
    pdf_requirements.write_text("weasyprint>=68.0\n", encoding="utf-8")

    written = toolchain.write_declarations(tmp_path)

    assert requirements.read_text(encoding="utf-8") == (
        "sphinx==8.0\nprodockit[index]>=0.1  # keep extras\nzensical~=0.0.1\n"
    )
    assert pdf_requirements.read_text(encoding="utf-8") == "weasyprint>=68.0\n"
    assert (tmp_path / ".python-version").read_text(encoding="utf-8") == "3.14\n"
    assert written == [tmp_path / ".python-version"]
    assert not (tmp_path / toolchain.TOOLCHAIN_MANIFEST).exists()


def test_failed_install_does_not_write_supported_declarations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _supported(monkeypatch)
    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda package: None if package == "zensical" else TESTED_VERSIONS[package],
    )
    monkeypatch.setattr(
        toolchain,
        "_run_resilient",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(toolchain.ToolchainError("failed")),
    )

    with pytest.raises(toolchain.ToolchainError, match="failed"):
        toolchain.apply(tmp_path)

    assert not (tmp_path / "requirements.txt").exists()
    assert not (tmp_path / toolchain.TOOLCHAIN_MANIFEST).exists()


def test_apply_verifies_versions_then_becomes_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = dict(TESTED_VERSIONS)
    versions["zensical"] = "0.0.1"
    monkeypatch.setattr(toolchain, "installed_python_version", lambda: TESTED_VERSIONS["python"])
    monkeypatch.setattr(
        toolchain, "installed_distribution_version", lambda package: versions[package]
    )
    monkeypatch.setattr(
        toolchain,
        "_fresh_distribution_versions",
        lambda packages: {package: versions[package] for package in packages},
    )

    def run(command, **_kwargs):  # type: ignore[no-untyped-def]
        if "pip" in command:
            versions["zensical"] = TESTED_VERSIONS["zensical"]

    monkeypatch.setattr(toolchain, "_run_resilient", run)

    assert toolchain.apply(tmp_path)
    assert not toolchain.plan(tmp_path).needs_work
    assert toolchain.apply(tmp_path) == []


def test_plan_respects_includes_constraints_and_markers(tmp_path, monkeypatch):
    requirements = tmp_path / "requirements.txt"
    original = b"prodockit[index]\r\n-r site.txt\r\n-c constraints.txt\r\n"
    requirements.write_bytes(original)
    (tmp_path / "site.txt").write_text(
        'Zensical\nmissing-package; python_version < "1"\n', encoding="utf-8"
    )
    (tmp_path / "constraints.txt").write_text("zensical<1\n", encoding="utf-8")
    _supported(monkeypatch)
    monkeypatch.setattr(toolchain, "dependency_repairs", lambda *_a, **_kw: ())

    assert not toolchain.plan(tmp_path).actions
    assert toolchain.write_declarations(tmp_path) == [tmp_path / ".python-version"]
    assert requirements.read_bytes() == original

    monkeypatch.setattr(
        toolchain,
        "installed_distribution_version",
        lambda package: "1.1" if package == "zensical" else TESTED_VERSIONS[package],
    )
    planned = toolchain.plan(tmp_path)
    assert [(action.package, action.supported) for action in planned.actions] == [
        ("zensical", "zensical<1")
    ]
    assert planned.commands[0][-2:] == ("-r", str(requirements))
