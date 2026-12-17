# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import prodockit
from prodockit import diagnostics
from prodockit import shared_files as shared_file_module
from prodockit.cli import main
from prodockit.diagnostics import DiagnosticReport, DiagnosticResult
from prodockit.pdf.runtime_prepare import RuntimeEnvironment
from prodockit.project_config import ProjectConfig


def test_read_only_git_probes_cannot_display_ssh_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, str] = {}

    def run(command, **kwargs):
        observed.update(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(diagnostics.subprocess, "run", run)

    diagnostics._run(["git", "ls-remote", "example", "HEAD"])

    assert observed["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in observed["GIT_SSH_COMMAND"]
    assert "StrictHostKeyChecking=yes" in observed["GIT_SSH_COMMAND"]


def test_public_github_template_check_uses_https() -> None:
    assert (
        diagnostics._diagnostic_template_remote("git@github.com:buckwem/prodockit-template.git")
        == "https://github.com/buckwem/prodockit-template.git"
    )
    assert (
        diagnostics._diagnostic_template_remote(
            "git@gitlab.surrey.ac.uk:csee/mb0105/prodockit-template.git"
        )
        == "git@gitlab.surrey.ac.uk:csee/mb0105/prodockit-template.git"
    )


def test_command_retries_only_a_timed_out_version_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def run(command, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, "v26.7.0\n", "")

    monkeypatch.setattr(diagnostics.shutil, "which", lambda _name: "node")
    monkeypatch.setattr(diagnostics, "_run", run)

    info = diagnostics._command("node", timeout_retries=1)

    assert attempts == 2
    assert info == diagnostics.CommandInfo("node", "node", "26.7.0")


def test_command_does_not_retry_an_ordinary_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def run(command, **_kwargs):
        nonlocal attempts
        attempts += 1
        return subprocess.CompletedProcess(command, 1, "", "broken")

    monkeypatch.setattr(diagnostics.shutil, "which", lambda _name: "node")
    monkeypatch.setattr(diagnostics, "_run", run)

    info = diagnostics._command("node", timeout_retries=1)

    assert attempts == 1
    assert info.error == "broken"


def test_repository_check_distinguishes_complete_and_shallow_history(tmp_path: Path) -> None:
    git = diagnostics.shutil.which("git")
    if git is None:
        pytest.skip("Git is required for the shallow repository test")

    source = tmp_path / "source"
    subprocess.run([git, "init", "-b", "main", str(source)], check=True, capture_output=True)
    subprocess.run(
        [git, "-C", str(source), "config", "user.name", "Tester"],
        check=True,
    )
    subprocess.run(
        [git, "-C", str(source), "config", "user.email", "tester@example.invalid"],
        check=True,
    )
    (source / "page.md").write_text("first\n", encoding="utf-8")
    subprocess.run([git, "-C", str(source), "add", "page.md"], check=True)
    subprocess.run([git, "-C", str(source), "commit", "-m", "First"], check=True)
    (source / "page.md").write_text("second\n", encoding="utf-8")
    subprocess.run([git, "-C", str(source), "commit", "-am", "Second"], check=True)

    complete = next(
        check for check in diagnostics._repository_checks(source, False) if check.id == "repository.git"
    )
    assert complete.status == "pass"
    assert complete.data["shallow"] is False

    shallow = tmp_path / "shallow"
    subprocess.run(
        [git, "clone", "--depth", "1", source.as_uri(), str(shallow)],
        check=True,
        capture_output=True,
    )
    result = next(
        check
        for check in diagnostics._repository_checks(shallow, False)
        if check.id == "repository.git"
    )

    assert result.status == "fail"
    assert "shallow" in result.summary.lower()
    assert any("git fetch --unshallow" in detail for detail in result.details)
    assert result.data["shallow"] is True


def test_path_comparison_handles_posix_and_windows_spellings() -> None:
    assert diagnostics.same_path("/opt/pdk", "/opt/pdk/", platform="linux")
    assert diagnostics.same_path(
        r"C:\Users\Writer\.venv", r"c:/users/writer/.venv", platform="win32"
    )


def test_path_comparison_uses_filesystem_identity_for_existing_aliases(tmp_path: Path) -> None:
    environment = tmp_path / "environment"
    environment.mkdir()
    alias = tmp_path / "environment-alias"
    alias.symlink_to(environment, target_is_directory=True)

    assert diagnostics.same_path(str(environment), str(alias))


def test_command_location_handles_windows_and_rejects_stale_path() -> None:
    assert diagnostics.command_in_environment(
        r"C:\project\.venv\Scripts\pdk.exe",
        r"C:\project\.venv",
        r"C:\project\.venv\Scripts",
        platform="win32",
    )
    assert not diagnostics.command_in_environment(
        r"C:\old\.venv\Scripts\pdk.exe",
        r"C:\project\.venv",
        r"C:\project\.venv\Scripts",
        platform="win32",
    )


def test_command_location_uses_filesystem_identity_for_script_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alias = "/alias/bin"
    scripts = "/environment/bin"
    monkeypatch.setattr(
        diagnostics,
        "same_path",
        lambda left, right, *, platform=None: (left, right) == (alias, scripts),
    )

    assert diagnostics.command_in_environment(
        f"{alias}/pdk",
        "/environment",
        scripts,
        platform="linux",
    )


def test_command_location_accepts_a_pipx_style_symlink(tmp_path: Path) -> None:
    prefix = tmp_path / "pipx" / "venvs" / "prodockit"
    command = prefix / "bin" / "pdk"
    command.parent.mkdir(parents=True)
    command.touch()
    shim = tmp_path / "bin" / "pdk"
    shim.parent.mkdir()
    shim.symlink_to(command)

    assert diagnostics.command_in_environment(str(shim), str(prefix), str(prefix / "bin"))


@pytest.mark.parametrize("scheme", ["http", "https", "HTTP", "HTTPS", "HtTpS"])
def test_support_evidence_hides_home_paths_and_remote_credentials(
    tmp_path: Path, scheme: str
) -> None:
    evidence = f"{Path.home()}/Library {scheme}://writer:secret@example.test/project"

    assert diagnostics._sanitise_text(evidence, tmp_path) == (
        f"~/Library {scheme}://example.test/project"
    )


def test_environment_reports_only_a_real_virtual_environment_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = tmp_path / "active"
    monkeypatch.setattr("prodockit.diagnostics.sys.prefix", str(active))
    monkeypatch.setattr("prodockit.diagnostics.sys.base_prefix", "/usr")
    monkeypatch.setattr("prodockit.diagnostics.sys.executable", str(active / "bin" / "python"))
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "stale"))

    checks = diagnostics._environment_checks(tmp_path)

    assert next(check for check in checks if check.id == "environment.virtual-env").status == "fail"


def test_environment_detects_python_and_pdk_from_different_interpreters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = tmp_path / ".venv"
    scripts = active / "bin"
    scripts.mkdir(parents=True)
    running = scripts / "python3.14"
    shell = scripts / "python"
    running.touch()
    shell.touch()
    monkeypatch.setattr("prodockit.diagnostics.sys.prefix", str(active))
    monkeypatch.setattr("prodockit.diagnostics.sys.base_prefix", "/opt/python3.14")
    monkeypatch.setattr("prodockit.diagnostics.sys.executable", str(running))
    monkeypatch.setattr(
        "prodockit.diagnostics.sys.version_info",
        SimpleNamespace(major=3, minor=14, micro=7),
    )
    monkeypatch.setattr(
        diagnostics.shutil, "which", lambda name: str(shell) if name == "python" else None
    )
    monkeypatch.setattr(
        diagnostics,
        "_probe_interpreter",
        lambda _command: (
            {
                "executable": str(shell),
                "prefix": str(active),
                "base_executable": "/opt/python3.12",
                "version": "3.12.5",
            },
            None,
        ),
    )

    check = diagnostics._interpreter_consistency_check(tmp_path)

    assert check.status == "fail"
    assert "different Python installations" in check.summary
    assert check.data["repair_interpreters"]["project"]["version"] == "3.14.7"
    plan = diagnostics.build_repair_dry_run(DiagnosticReport("zensical.toml", ".", False, (check,)))
    candidate = plan.candidates[0]
    assert candidate.status == "available"
    assert [choice.id for choice in candidate.choices] == [
        "rebuild-with-project-python",
        "rebuild-with-shell-python",
        "leave-unchanged",
    ]
    assert candidate.choices[-1].default


def test_project_transaction_adds_quarantine_to_gitignore_and_rolls_it_back(
    tmp_path: Path,
) -> None:
    (tmp_path / ".git").mkdir()
    ignore = tmp_path / ".gitignore"
    ignore.write_text(".venv/\n", encoding="utf-8")
    transaction = diagnostics.RepairTransaction(
        tmp_path,
        action_id="test",
        check_id="environment.interpreters",
        choice_id="test",
        timestamp="20260905T190000.000000Z",
    )

    transaction.begin()

    assert ".prodockit-quarantine/" in ignore.read_text(encoding="utf-8")
    transaction.rollback("test rollback")
    assert ignore.read_text(encoding="utf-8") == ".venv/\n"


def test_mixed_environment_repair_archives_rebuilds_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = tmp_path / ".venv"
    scripts = environment / "bin"
    scripts.mkdir(parents=True)
    (scripts / "python3.14").write_text("old interpreter", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("prodockit>=0.60.0\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    base = tmp_path / "base-python3.14"
    base.write_text("base", encoding="utf-8")
    fingerprint = "inspected-environment"
    check = DiagnosticResult(
        "environment.interpreters",
        "Environment and installation",
        "fail",
        "mixed",
        data={"repair_fingerprint": fingerprint},
    )
    monkeypatch.setattr(diagnostics.sys, "platform", "darwin")
    monkeypatch.setattr(diagnostics.sys, "prefix", str(environment))
    monkeypatch.setattr(diagnostics, "_interpreter_consistency_check", lambda _root: check)
    monkeypatch.setattr(
        diagnostics,
        "_probe_interpreter",
        lambda _command: (
            {
                "executable": str(base),
                "prefix": str(tmp_path / "base"),
                "base_executable": str(base),
                "version": "3.14.7",
            },
            None,
        ),
    )
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if command[1:3] == ["-m", "venv"]:
            rebuilt = Path(command[-1]) / "bin"
            rebuilt.mkdir(parents=True)
            (rebuilt / "python").write_text("new interpreter", encoding="utf-8")
            (rebuilt / "pdk").write_text("launcher", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "0.60.0\n", "")

    monkeypatch.setattr(diagnostics, "_run", run)

    result = diagnostics.repair_mixed_virtual_environment(
        tmp_path,
        base_executable=str(base),
        expected_fingerprint=fingerprint,
        timestamp="20260905T191500.000000Z",
    )

    assert result.status == "applied"
    assert (environment / "bin" / "python").read_text(encoding="utf-8") == "new interpreter"
    assert (
        tmp_path
        / ".prodockit-quarantine/diagnostics/20260905T191500.000000Z/files/.venv/bin/python3.14"
    ).read_text(encoding="utf-8") == "old interpreter"
    assert ".prodockit-quarantine/" in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert any(command[1:3] == ["-m", "venv"] for command in commands)
    assert any(
        any(argument.endswith("requirements.txt") for argument in command) for command in commands
    )
    assert commands[-1] == [
        str(environment / "bin" / "python"),
        "-c",
        "import prodockit, zensical; print(prodockit.__version__)",
    ]


def test_environment_rejects_the_setup_venv_inside_a_bootstrapped_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_environment = tmp_path / ".venv"
    project_environment.mkdir()
    setup_environment = tmp_path.parent / "setup-environment"
    setup_environment.mkdir()
    monkeypatch.setattr("prodockit.diagnostics.sys.prefix", str(setup_environment))
    monkeypatch.setattr("prodockit.diagnostics.sys.base_prefix", "/usr")
    monkeypatch.setattr(
        "prodockit.diagnostics.sys.executable", str(setup_environment / "bin" / "python")
    )
    monkeypatch.setenv("VIRTUAL_ENV", str(setup_environment))

    check = next(
        check
        for check in diagnostics._environment_checks(tmp_path)
        if check.id == "environment.virtual-env"
    )

    assert check.status == "fail"
    assert check.summary == "Active Python is not the project's .venv"
    from prodockit.environment import project_environment_activation_command

    assert project_environment_activation_command() in check.details[-1]
    assert "rerun `pdk diag`" in check.details[-1]


def test_diagnostics_offers_the_pending_standard_asset_repair() -> None:
    check = DiagnosticResult(
        "maintenance.adopt-readiness",
        "Repository and template maintenance",
        "warn",
        "Adopt has one integration activity to apply",
        (),
        {
            "pending": ["core"],
            "core_fingerprint": "planned-state",
            "core_paths": [
                "zensical.toml",
                "docs/stylesheets/pdk.css",
                "docs/stylesheets/extra.css",
                "docs/stylesheets/pdk-pdf.css",
                "docs/stylesheets/print.css",
                "docs/javascripts/pdk.js",
                "docs/javascripts/extra.js",
            ],
        },
    )

    plan = diagnostics.build_repair_dry_run(DiagnosticReport("zensical.toml", ".", False, (check,)))
    candidate = plan.candidates[0]

    assert candidate.id == "maintenance.adopt-readiness.core-assets"
    assert candidate.status == "available"
    assert candidate.choices[0].id == "apply-core-assets"
    assert "docs/javascripts/pdk.js" in candidate.choices[0].affected_paths


def test_diagnostics_repairs_standard_assets_and_preserves_user_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prodockit.adopt import Step

    (tmp_path / "zensical.toml").write_text(
        """[project]
site_name = "Existing"
extra_javascript = ["javascripts/extra.js"]

[project.markdown_extensions]
""",
        encoding="utf-8",
    )
    scripts = tmp_path / "docs/javascripts"
    scripts.mkdir(parents=True)
    extra_js = scripts / "extra.js"
    extra_js.write_text("// author behaviour\\n", encoding="utf-8")
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step("core", "Integrate", "Standard authoring components", "ok", "aligned")
        ],
    )

    result = diagnostics.repair_adopt_core_assets(
        tmp_path,
        options={"mermaid": False, "maths": False},
        expected_fingerprint=diagnostics._adopt_core_fingerprint(tmp_path),
        timestamp="20260908T120000.000000Z",
    )

    config = (tmp_path / "zensical.toml").read_text(encoding="utf-8")
    assert result.status == "applied"
    assert (scripts / "pdk.js").is_file()
    assert extra_js.read_text(encoding="utf-8") == "// author behaviour\\n"
    assert config.index('"javascripts/pdk.js"') < config.index('"javascripts/extra.js"')
    assert all(
        (tmp_path / "docs/stylesheets" / name).is_file()
        for name in ("pdk.css", "extra.css")
    )
    assert result.manifest is not None


def test_diagnostics_reports_the_same_pending_adopt_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.adopt import AdoptChoiceResolution, AdoptOptions, Step

    monkeypatch.setattr(
        "prodockit.adopt.resolve_options",
        lambda _root: AdoptChoiceResolution(AdoptOptions(), "defaults", False),
    )
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step(
                "dependency",
                "Integrate",
                "Supported toolchain",
                "missing",
                "align version declarations in .prodockit-toolchain.toml",
            ),
            Step(
                "core",
                "Integrate",
                "Standard authoring components",
                "missing",
                "add the standard extensions and shared website styles",
            ),
            Step(
                "choices",
                "Integrate",
                "Component choices",
                "missing",
                "save the default component choices in .prodockit-components.toml",
            ),
            Step("verify", "Verify", "Ready for local build", "wait", "apply first"),
        ],
    )

    check = diagnostics._adopt_readiness_checks(tmp_path, online=False)[0]

    assert check.status == "warn"
    assert check.summary == "Adopt has 3 integration activities to apply"
    assert check.data["pending"] == ["dependency", "core", "choices"]
    assert "Supported toolchain" in check.details[0]
    assert "Standard authoring components" in check.details[1]
    assert "Component choices" in check.details[2]


@pytest.mark.parametrize("version", ("3.11", "3.12", "3.13"))
def test_diagnostics_warns_for_compatibility_tested_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    from prodockit import toolchain
    from prodockit.adopt import AdoptChoiceResolution, AdoptOptions, Step

    monkeypatch.setattr(toolchain, "installed_python_version", lambda: version)
    monkeypatch.setattr(
        "prodockit.adopt.resolve_options",
        lambda _root: AdoptChoiceResolution(AdoptOptions(), "defaults", False),
    )
    blocked = toolchain.plan(tmp_path).blocked
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step("dependency", "Integrate", "Supported toolchain", "wrong", blocked),
            Step("core", "Integrate", "Standard components", "missing", "add styles"),
        ],
    )

    check = diagnostics._adopt_readiness_checks(tmp_path, online=False)[0]

    assert check.status == "warn"
    assert f"Python {version} is supported for use" in check.summary
    assert "full Adopt toolchain integration is qualified on Python 3.14" in check.details[0]
    assert check.data["adopt_blocked_by_python"] is True
    assert "Standard components: add styles" in check.details
    assert diagnostics._adopt_candidates(check)[0].status == "manual"


@pytest.mark.parametrize("version", ("3.9", "3.15"))
def test_diagnostics_still_fails_for_unsupported_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    from prodockit import toolchain
    from prodockit.adopt import AdoptChoiceResolution, AdoptOptions, Step

    monkeypatch.setattr(toolchain, "installed_python_version", lambda: version)
    monkeypatch.setattr(
        "prodockit.adopt.resolve_options",
        lambda _root: AdoptChoiceResolution(AdoptOptions(), "defaults", False),
    )
    blocked = toolchain.plan(tmp_path).blocked
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step("dependency", "Integrate", "Supported toolchain", "wrong", blocked),
        ],
    )

    check = diagnostics._adopt_readiness_checks(tmp_path, online=False)[0]

    assert check.status == "fail"
    assert check.data["adopt_blocked_by_python"] is False


def test_diagnostics_still_fails_for_other_adopt_blockers_on_supported_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit import toolchain
    from prodockit.adopt import AdoptChoiceResolution, AdoptOptions, Step

    monkeypatch.setattr(toolchain, "installed_python_version", lambda: "3.12")
    monkeypatch.setattr(
        "prodockit.adopt.resolve_options",
        lambda _root: AdoptChoiceResolution(AdoptOptions(), "defaults", False),
    )
    blocked = toolchain.plan(tmp_path).blocked
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step("dependency", "Integrate", "Supported toolchain", "wrong", blocked),
            Step("core", "Integrate", "Standard components", "wrong", "invalid project file"),
        ],
    )

    check = diagnostics._adopt_readiness_checks(tmp_path, online=False)[0]

    assert check.status == "fail"
    assert check.data["blockers"] == ["dependency", "core"]


def test_diagnostics_passes_when_adopt_is_aligned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.adopt import AdoptChoiceResolution, AdoptOptions, Step

    monkeypatch.setattr(
        "prodockit.adopt.resolve_options",
        lambda _root: AdoptChoiceResolution(AdoptOptions(), "defaults", False),
    )
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step("dependency", "Integrate", "Supported toolchain", "ok", "aligned"),
            Step("core", "Integrate", "Standard authoring components", "ok", "aligned"),
            Step("verify", "Verify", "Ready for local build", "ok", "ready"),
        ],
    )

    check = diagnostics._adopt_readiness_checks(tmp_path, online=False)[0]

    assert check.status == "pass"
    assert check.data["pending"] == []


def test_adopt_readiness_does_not_turn_a_valid_non_venv_ci_run_into_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.adopt import AdoptChoiceResolution, AdoptOptions, Step

    monkeypatch.setattr(
        "prodockit.adopt.resolve_options",
        lambda _root: AdoptChoiceResolution(AdoptOptions(), "defaults", False),
    )
    monkeypatch.setattr(
        "prodockit.adopt.assess",
        lambda _root, _options, **_kwargs: [
            Step("project", "Assess", "Existing project", "ok", "valid"),
            Step(
                "environment",
                "Assess",
                "Active project environment",
                "wrong",
                "activate the project's virtual environment first",
            ),
            Step("dependency", "Integrate", "Supported toolchain", "ok", "aligned"),
            Step("core", "Integrate", "Standard components", "ok", "aligned"),
            Step("verify", "Verify", "Ready for local build", "wait", "activate first"),
        ],
    )

    check = diagnostics._adopt_readiness_checks(tmp_path, online=False)[0]

    assert check.status == "pass"
    assert check.data["blockers"] == []
    assert check.data["pending"] == []


def test_installation_detects_stale_path_and_dependency_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = prodockit.__version__
    monkeypatch.setattr(diagnostics, "_distribution_version", lambda _name: version)
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, str(tmp_path / "old" / "bin" / name), version),
    )
    monkeypatch.setattr("prodockit.diagnostics.sys.prefix", str(tmp_path / "active"))
    monkeypatch.setattr(
        "prodockit.diagnostics.sysconfig.get_path",
        lambda _name: str(tmp_path / "active" / "bin"),
    )
    monkeypatch.setattr(
        diagnostics,
        "_run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 1, "broken-package requires missing-package\n", ""
        ),
    )
    monkeypatch.setattr("prodockit.diagnostics.importlib.metadata.distributions", lambda: [])

    checks = diagnostics._installation_checks(tmp_path)

    assert next(check for check in checks if check.id == "installation.commands").status == "fail"
    dependencies = next(check for check in checks if check.id == "installation.dependencies")
    assert dependencies.status == "fail"
    assert "broken-package" in dependencies.details[0]


def _dist_info(
    site_packages: Path,
    directory: str,
    *,
    name: str | None,
    version: str | None,
) -> Path:
    path = site_packages / directory
    path.mkdir(parents=True)
    fields = []
    if name is not None:
        fields.append(f"Name: {name}")
    if version is not None:
        fields.append(f"Version: {version}")
    if fields:
        (path / "METADATA").write_text("\n".join(fields) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("ui_name", ["zensical-ui", None])
def test_zensical_ui_metadata_is_not_a_duplicate_zensical_distribution(
    tmp_path: Path, ui_name: str | None
) -> None:
    site_packages = tmp_path / "site-packages"
    _dist_info(site_packages, "zensical-0.1.0.dist-info", name="zensical", version="0.1.0")
    _dist_info(
        site_packages,
        "zensical_ui-0.0.41.dist-info",
        name=ui_name,
        version="0.0.41" if ui_name else None,
    )

    entries = diagnostics._repair_metadata_entries((site_packages,))
    assert [(entry.distribution, entry.version) for entry in entries] == [
        ("zensical", "0.1.0")
    ]


@pytest.mark.parametrize(
    "library_path",
    ("lib/python3.14/site-packages", "Lib/site-packages"),
)
def test_metadata_repair_quarantines_only_provably_stale_supported_distributions(
    tmp_path: Path,
    library_path: str,
) -> None:
    prefix = tmp_path / "environment"
    site_packages = prefix / library_path
    current_prodockit = _dist_info(
        site_packages,
        "prodockit-0.56.0.dist-info",
        name="Prodockit",
        version="0.56.0",
    )
    stale_prodockit = _dist_info(
        site_packages,
        "prodockit-0.41.0.dist-info",
        name="prodockit",
        version="0.41.0",
    )
    current_zensical = _dist_info(
        site_packages,
        "zensical-0.0.58.dist-info",
        name="Zensical",
        version="0.0.58",
    )
    stale_zensical = _dist_info(
        site_packages,
        "~ensical-0.0.55.dist-info",
        name=None,
        version=None,
    )
    unrelated = _dist_info(
        site_packages,
        "example-1.0.dist-info",
        name="example",
        version="1.0",
    )

    result = diagnostics.repair_distribution_metadata(
        tmp_path,
        prefix=prefix,
        base_prefix=tmp_path / "system-python",
        site_packages=(site_packages,),
        current_versions={"prodockit": "0.56.0", "zensical": "0.0.58"},
        timestamp="20260903T120000.000000Z",
    )

    assert result.status == "repaired"
    assert len(result.moved) == 2
    assert current_prodockit.is_dir()
    assert current_zensical.is_dir()
    assert unrelated.is_dir(), "--apply must leave every other distribution untouched"
    assert not stale_prodockit.exists()
    assert not stale_zensical.exists()
    quarantine = prefix / ".prodockit-quarantine/diagnostics/20260903T120000.000000Z"
    manifest = json.loads((quarantine / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "applied"
    assert manifest["action"] == {
        "check_id": "installation.metadata",
        "choice_id": "quarantine-stale-metadata",
        "confirmation": "y",
        "id": "installation.metadata.quarantine-stale",
    }
    assert {entry["distribution"] for entry in manifest["entries"]} == {
        "prodockit",
        "zensical",
    }
    assert all(len(entry["sha256"]) == 64 for entry in manifest["entries"])
    assert all(not Path(entry["original"]).is_absolute() for entry in manifest["entries"])


def test_metadata_repair_refuses_ambiguous_duplicates_without_moving_them(
    tmp_path: Path,
) -> None:
    prefix = tmp_path / "venv"
    site_packages = prefix / "lib/site-packages"
    first = _dist_info(
        site_packages,
        "prodockit-0.56.0.dist-info",
        name="prodockit",
        version="0.56.0",
    )
    second = _dist_info(
        site_packages,
        "prodockit-copy-0.56.0.dist-info",
        name="prodockit",
        version="0.56.0",
    )

    with pytest.raises(diagnostics.MetadataRepairError, match="cannot prove which metadata"):
        diagnostics.repair_distribution_metadata(
            tmp_path,
            prefix=prefix,
            base_prefix=tmp_path / "system-python",
            site_packages=(site_packages,),
            current_versions={"prodockit": "0.56.0"},
        )

    assert first.is_dir()
    assert second.is_dir()
    assert not (prefix / ".prodockit-quarantine").exists()


def test_metadata_repair_revalidates_the_inspected_fingerprint_before_mutation(
    tmp_path: Path,
) -> None:
    prefix = tmp_path / "venv"
    site_packages = prefix / "lib/site-packages"
    _dist_info(
        site_packages,
        "prodockit-0.56.0.dist-info",
        name="prodockit",
        version="0.56.0",
    )
    stale = _dist_info(
        site_packages,
        "prodockit-0.41.0.dist-info",
        name="prodockit",
        version="0.41.0",
    )
    entries = diagnostics._repair_metadata_entries((site_packages,))
    fingerprint = diagnostics._metadata_repair_fingerprint(entries)
    (stale / "changed-after-plan.txt").write_text("changed\n", encoding="utf-8")

    with pytest.raises(diagnostics.MetadataRepairError, match="plan became stale"):
        diagnostics.repair_distribution_metadata(
            tmp_path,
            prefix=prefix,
            base_prefix=tmp_path / "system-python",
            site_packages=(site_packages,),
            current_versions={"prodockit": "0.56.0"},
            expected_fingerprint=fingerprint,
        )

    assert stale.is_dir()
    assert not (prefix / ".prodockit-quarantine").exists()


def test_metadata_repair_refuses_system_python_and_paths_outside_the_environment(
    tmp_path: Path,
) -> None:
    prefix = tmp_path / "python"
    with pytest.raises(diagnostics.MetadataRepairError, match="active virtual environment"):
        diagnostics.repair_distribution_metadata(
            tmp_path,
            prefix=prefix,
            base_prefix=prefix,
            site_packages=(prefix / "lib/site-packages",),
        )

    outside = tmp_path / "elsewhere/site-packages"
    outside.mkdir(parents=True)
    with pytest.raises(diagnostics.MetadataRepairError, match="outside the active environment"):
        diagnostics.repair_distribution_metadata(
            tmp_path,
            prefix=prefix,
            base_prefix=tmp_path / "system-python",
            site_packages=(outside,),
        )


def test_metadata_repair_rolls_back_when_rediscovery_is_not_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = tmp_path / "venv"
    site_packages = prefix / "lib/site-packages"
    current = _dist_info(
        site_packages,
        "prodockit-0.56.0.dist-info",
        name="prodockit",
        version="0.56.0",
    )
    stale = _dist_info(
        site_packages,
        "prodockit-0.41.0.dist-info",
        name="prodockit",
        version="0.41.0",
    )
    discovered = diagnostics._repair_metadata_entries((site_packages,))
    monkeypatch.setattr(diagnostics, "_repair_metadata_entries", lambda _roots: discovered)

    with pytest.raises(diagnostics.MetadataRepairError, match="verification still found"):
        diagnostics.repair_distribution_metadata(
            tmp_path,
            prefix=prefix,
            base_prefix=tmp_path / "system-python",
            site_packages=(site_packages,),
            current_versions={"prodockit": "0.56.0"},
            timestamp="failed-verification",
        )

    assert current.is_dir()
    assert stale.is_dir(), "a failed verification must restore quarantined metadata"


def test_repair_transaction_refuses_external_and_symlinked_targets(tmp_path: Path) -> None:
    boundary = tmp_path / "project"
    boundary.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    link = boundary / "link.txt"
    link.symlink_to(outside)
    transaction = diagnostics.RepairTransaction(
        boundary,
        action_id="example.apply",
        check_id="dependencies.shared-files",
        choice_id="replace",
        timestamp="contained",
    )

    with pytest.raises(diagnostics.RepairTransactionError, match="symlinked"):
        transaction.quarantine_path(link, backup_name="link.txt")
    with pytest.raises(diagnostics.RepairTransactionError, match="outside"):
        transaction.quarantine_path(outside, backup_name="outside.txt")
    ordinary = boundary / "ordinary.txt"
    ordinary.write_text("ordinary\n", encoding="utf-8")
    with pytest.raises(diagnostics.RepairTransactionError, match="quarantine path outside"):
        transaction.quarantine_path(ordinary, backup_name="../../../escape.txt")

    assert outside.read_text(encoding="utf-8") == "outside\n"
    assert ordinary.read_text(encoding="utf-8") == "ordinary\n"


def test_repair_transaction_rolls_back_one_action_and_records_recovery(
    tmp_path: Path,
) -> None:
    boundary = tmp_path / "project"
    target = boundary / "managed.txt"
    target.parent.mkdir()
    target.write_text("original\n", encoding="utf-8")
    transaction = diagnostics.RepairTransaction(
        boundary,
        action_id="example.apply",
        check_id="dependencies.shared-files",
        choice_id="replace",
        timestamp="rollback",
    )

    transaction.begin()
    transaction.quarantine_path(target, backup_name="managed.txt")
    transaction.rollback("verification failed")

    assert target.read_text(encoding="utf-8") == "original\n"
    manifest = json.loads(transaction.manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "rolled-back"
    assert manifest["entries"][0]["original"] == "managed.txt"
    assert manifest["entries"][0]["backup"] == "files/managed.txt"


def test_repair_transaction_stops_and_reports_both_paths_when_rollback_fails(
    tmp_path: Path,
) -> None:
    boundary = tmp_path / "project"
    target = boundary / "managed.txt"
    target.parent.mkdir()
    target.write_text("original\n", encoding="utf-8")
    transaction = diagnostics.RepairTransaction(
        boundary,
        action_id="example.apply",
        check_id="dependencies.shared-files",
        choice_id="replace",
        timestamp="rollback-failure",
    )
    transaction.begin()
    transaction.quarantine_path(target, backup_name="managed.txt")
    target.write_text("conflicting replacement\n", encoding="utf-8")

    with pytest.raises(diagnostics.RepairRollbackError) as raised:
        transaction.rollback("verification failed")

    message = str(raised.value)
    assert str(target) in message
    assert str(transaction.quarantine / "files") in message
    manifest = json.loads(transaction.manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "rollback-failed"


def test_stage3_shared_file_adapter_reuses_installed_bytes_transactionally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / shared_file_module.MANIFEST).write_text(
        'version = 1\n\n[[files]]\nsource = "pdk.css"\ntarget = "docs/stylesheets/pdk.css"\n',
        encoding="utf-8",
    )
    target = tmp_path / "docs/stylesheets/pdk.css"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"author copy\n")
    monkeypatch.setattr(shared_file_module, "resource_bytes", lambda _source: b"installed\n")
    state = shared_file_module.inspect(tmp_path)[0]

    result = diagnostics.repair_shared_file(
        tmp_path,
        state.file.target,
        expected_status=state.status,
        expected_actual_sha256=state.actual_sha256,
        expected_sha256=state.expected_sha256,
        timestamp="shared-file",
    )

    assert result.status == "applied"
    assert target.read_bytes() == b"installed\n"
    manifest = json.loads((tmp_path / result.manifest).read_text(encoding="utf-8"))
    assert manifest["status"] == "applied"
    assert manifest["entries"][0]["original"] == "docs/stylesheets/pdk.css"
    assert manifest["entries"][0]["operation"] == "backup"


def test_stage3_shared_file_adapter_refuses_a_stale_plan_without_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / shared_file_module.MANIFEST).write_text(
        'version = 1\n\n[[files]]\nsource = "pdk.css"\ntarget = "docs/stylesheets/pdk.css"\n',
        encoding="utf-8",
    )
    target = tmp_path / "docs/stylesheets/pdk.css"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"before\n")
    monkeypatch.setattr(shared_file_module, "resource_bytes", lambda _source: b"installed\n")
    state = shared_file_module.inspect(tmp_path)[0]
    target.write_bytes(b"changed after inspection\n")

    with pytest.raises(diagnostics.RepairTransactionError, match="became stale"):
        diagnostics.repair_shared_file(
            tmp_path,
            state.file.target,
            expected_status=state.status,
            expected_actual_sha256=state.actual_sha256,
            expected_sha256=state.expected_sha256,
        )

    assert target.read_bytes() == b"changed after inspection\n"
    assert not (tmp_path / ".prodockit-quarantine").exists()


def test_stage3_shared_file_adapter_can_create_and_roll_back_a_missing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / shared_file_module.MANIFEST).write_text(
        'version = 1\n\n[[files]]\nsource = "pdk.css"\ntarget = "new/path/pdk.css"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(shared_file_module, "resource_bytes", lambda _source: b"installed\n")
    state = shared_file_module.inspect(tmp_path)[0]
    real_inspect = diagnostics.inspect_shared_files
    calls = 0

    def never_verifies(root: Path) -> list[shared_file_module.SharedFileState]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return real_inspect(root)
        return [state]

    monkeypatch.setattr(diagnostics, "inspect_shared_files", never_verifies)

    with pytest.raises(diagnostics.RepairTransactionError, match="rolled back"):
        diagnostics.repair_shared_file(
            tmp_path,
            state.file.target,
            expected_status="missing",
            expected_actual_sha256=None,
            expected_sha256=state.expected_sha256,
            timestamp="missing-rollback",
        )

    assert not (tmp_path / state.file.target).exists()
    assert not (tmp_path / "new").exists()
    manifest = json.loads(
        (tmp_path / ".prodockit-quarantine/diagnostics/missing-rollback/manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["status"] == "rolled-back"


def test_stage3_pin_adapter_uses_a_detected_version_and_preserves_crlf(
    tmp_path: Path,
) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_bytes(b'dependencies = [\r\n  "zensical>=0.0.57", # keep this comment\r\n]\r\n')
    workflow = tmp_path / ".github/workflows/docs.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes(b'jobs:\r\n  docs:\r\n    run: pip install "zensical==0.0.58"\r\n')
    fingerprint = diagnostics._pin_state_fingerprint(tmp_path, "zensical")

    result = diagnostics.repair_pin_declarations(
        tmp_path,
        "zensical",
        "0.0.58",
        expected_fingerprint=fingerprint,
        timestamp="pin",
    )

    assert result.status == "applied"
    assert b'"zensical>=0.0.58", # keep this comment\r\n' in pyproject.read_bytes()
    assert workflow.read_bytes().count(b"\r\n") == 3
    manifest = json.loads((tmp_path / result.manifest).read_text(encoding="utf-8"))
    assert manifest["entries"][0]["original"] == "pyproject.toml"


def test_stage3_pin_adapter_refuses_an_undetected_or_stale_version(tmp_path: Path) -> None:
    requirement = tmp_path / "requirements.txt"
    requirement.write_text("zensical==0.0.57\nzensical==0.0.58\n", encoding="utf-8")
    fingerprint = diagnostics._pin_state_fingerprint(tmp_path, "zensical")

    with pytest.raises(diagnostics.RepairTransactionError, match="not a bounded"):
        diagnostics.repair_pin_declarations(
            tmp_path,
            "zensical",
            "9.9.9",
            expected_fingerprint=fingerprint,
        )
    requirement.write_text("zensical==0.0.57\n", encoding="utf-8")
    with pytest.raises(diagnostics.RepairTransactionError, match="became stale"):
        diagnostics.repair_pin_declarations(
            tmp_path,
            "zensical",
            "0.0.57",
            expected_fingerprint=fingerprint,
        )
    assert not (tmp_path / ".prodockit-quarantine").exists()


def _project(tmp_path: Path, *, required: bool) -> ProjectConfig:
    extensions = (
        {
            "pymdownx.superfences": {"custom_fences": [{"name": "mermaid"}]},
            "pymdownx.arithmatex": {},
        }
        if required
        else {}
    )
    if required:
        docs = tmp_path / "docs"
        docs.mkdir(exist_ok=True)
        (docs / "index.md").write_text(
            "```mermaid\ngraph LR\n  A --> B\n```\n\nThe area is $a^2$.\n",
            encoding="utf-8",
        )
    return ProjectConfig(
        path=tmp_path / "zensical.toml",
        project={"extra": {"pdf_output": "site/document.pdf"} if required else {}},
        nav_pages=(),
        markdown_extensions=extensions,
    )


def test_pdf_configuration_check_warns_about_legacy_fallback(tmp_path: Path) -> None:
    config = ProjectConfig(
        path=tmp_path / "zensical.toml",
        project={"extra": {"pdf_page_size": "Letter"}},
        nav_pages=(),
        markdown_extensions={},
    )

    check = diagnostics._pdf_configuration_check(config)

    assert check.status == "warn"
    assert "project.extra.pdf_page_size -> pdk-pdf.toml [document].page_size" in check.details


def test_pdf_configuration_check_fails_for_conflicting_legacy_value(tmp_path: Path) -> None:
    (tmp_path / "pdk-pdf.toml").write_text(
        'schema_version = 1\n[document]\npage_size = "A5"\n',
        encoding="utf-8",
    )
    config = ProjectConfig(
        path=tmp_path / "zensical.toml",
        project={"extra": {"pdf_page_size": "Letter"}},
        nav_pages=(),
        markdown_extensions={},
    )

    check = diagnostics._pdf_configuration_check(config)

    assert check.status == "fail"
    assert (
        "project.extra.pdf_page_size conflicts with pdk-pdf.toml "
        "[document].page_size" in check.details[0]
    )
    assert "ignored because pdk-pdf.toml wins" not in check.details[0]


def test_pdf_configuration_check_warns_for_matching_shadowed_value(tmp_path: Path) -> None:
    (tmp_path / "pdk-pdf.toml").write_text(
        'schema_version = 1\n[document]\npage_size = "A5"\n',
        encoding="utf-8",
    )
    config = ProjectConfig(
        path=tmp_path / "zensical.toml",
        project={"extra": {"pdf_page_size": "A5"}},
        nav_pages=(),
        markdown_extensions={},
    )

    check = diagnostics._pdf_configuration_check(config)

    assert check.status == "warn"
    assert "matches pdk-pdf.toml; remove the legacy setting" in check.details[0]


def test_missing_downloadable_renderers_are_deferred_until_first_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(diagnostics, "standalone_weasyprint_available", lambda _env: False)
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, None, None, "not found"),
    )
    monkeypatch.setattr(
        diagnostics,
        "_probe_weasyprint_import",
        lambda *_args: subprocess.CompletedProcess([], 1, "", "ImportError: not found"),
    )

    optional = diagnostics._renderer_checks(_project(tmp_path, required=False), tmp_path)
    required = diagnostics._renderer_checks(_project(tmp_path, required=True), tmp_path)

    assert not [check for check in optional if check.status == "fail"]
    optional_by_id = {check.id: check for check in optional}
    for check_id in (
        "renderer.node",
        "renderer.mermaid",
        "renderer.mathjax",
    ):
        assert optional_by_id[check_id].status == "warn"
        assert optional_by_id[check_id].data["required"] is False
    required_by_id = {check.id: check for check in required}
    assert not [check for check in required if check.status == "fail"]
    assert required_by_id["renderer.weasyprint"].status == "warn"
    assert required_by_id["renderer.weasyprint"].data["deferred"] is True
    assert required_by_id["renderer.node"].status == "warn"
    assert required_by_id["renderer.node"].data["deferred"] is True
    assert "pdk pdf" in required_by_id["renderer.weasyprint"].details[0]
    assert any("pdk pdf" in detail for detail in required_by_id["renderer.node"].details)
    if sys.platform != "win32":
        pango_command = (
            "brew install pango"
            if sys.platform == "darwin"
            else "sudo apt update && sudo apt install -y libpango-1.0-0"
        )
        assert any(
            pango_command in detail
            for detail in required_by_id["renderer.weasyprint"].details
        )
    for check_id in (
        "renderer.pandoc",
        "renderer.fonts",
        "renderer.mermaid",
        "renderer.mathjax",
    ):
        assert required_by_id[check_id].status == "warn"
        assert "will be prepared on first use" in required_by_id[check_id].summary


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses the standalone runtime")
def test_invalid_pdf_requirements_fail_diagnostics_for_a_pdf_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(diagnostics, "standalone_weasyprint_available", lambda _env: False)
    (tmp_path / "pdf-requirements.txt").write_text("requests>=2\n", encoding="utf-8")
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, None, None, "not found"),
    )

    checks = diagnostics._renderer_checks(_project(tmp_path, required=True), tmp_path)
    weasyprint = next(check for check in checks if check.id == "renderer.weasyprint")

    assert weasyprint.status == "fail"
    assert weasyprint.summary == "PDF Python requirements are invalid"
    assert "only PDF runtime packages" in weasyprint.details[0]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses the standalone runtime")
def test_established_pdf_requirements_turn_a_broken_import_into_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(diagnostics, "standalone_weasyprint_available", lambda _env: False)
    monkeypatch.setattr(
        diagnostics, "pdf_python_requirements_prepared", lambda _path, **_kwargs: True
    )
    monkeypatch.setattr(
        diagnostics, "pdf_python_requirements_established", lambda _path, **_kwargs: True
    )
    monkeypatch.setattr(
        diagnostics,
        "_probe_weasyprint_import",
        lambda *_args: subprocess.CompletedProcess([], 1, "", "native loader failed"),
    )

    checks = diagnostics._renderer_checks(_project(tmp_path, required=True), tmp_path)
    weasyprint = next(check for check in checks if check.id == "renderer.weasyprint")

    assert weasyprint.status == "fail"
    assert "cannot import" in weasyprint.summary


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses the standalone runtime")
def test_established_pdf_requirements_with_a_removed_package_fail_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(diagnostics, "standalone_weasyprint_available", lambda _env: False)
    monkeypatch.setattr(
        diagnostics, "pdf_python_requirements_prepared", lambda _path, **_kwargs: False
    )
    monkeypatch.setattr(
        diagnostics, "pdf_python_requirements_established", lambda _path, **_kwargs: True
    )

    checks = diagnostics._renderer_checks(_project(tmp_path, required=True), tmp_path)
    weasyprint = next(check for check in checks if check.id == "renderer.weasyprint")

    assert weasyprint.status == "fail"
    assert "no longer satisfied" in weasyprint.details[0]


def test_missing_node_remains_a_failure_after_mathjax_has_been_prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = diagnostics._project_cached_runtime_check

    def cached_runtime(config, root, *, component, required):
        if component == "mathjax":
            return DiagnosticResult(
                "renderer.mathjax",
                "Rendering toolchain",
                "pass",
                "Project-local MathJax 4.0.0 is healthy",
                data={"required": required, "deferred": False},
            )
        return original(config, root, component=component, required=required)

    monkeypatch.setattr(diagnostics, "_project_cached_runtime_check", cached_runtime)
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, None, None, "not found"),
    )
    monkeypatch.setattr(
        diagnostics,
        "_probe_weasyprint_import",
        lambda *_args: subprocess.CompletedProcess([], 0, "69.0\n", ""),
    )

    checks = diagnostics._renderer_checks(_project(tmp_path, required=True), tmp_path)
    node = next(check for check in checks if check.id == "renderer.node")

    assert node.status == "fail"
    assert node.data["required"] is True
    assert node.data.get("deferred") is not True


def test_explicit_mathjax_diagnostic_checks_selected_script_not_jit_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _project(tmp_path, required=True)
    config.project["extra"]["pdf_tex2svg_script"] = "tools/mathjax/tex2svg.js"
    script = tmp_path / "tools" / "mathjax" / "tex2svg.js"
    script.parent.mkdir(parents=True)
    script.write_text("// missing npm dependencies\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(diagnostics, "cached_node", lambda *_args: tmp_path / "managed/node")
    monkeypatch.setattr(
        diagnostics,
        "probe_mathjax",
        lambda _node, _script: SimpleNamespace(error="Cannot find module 'mathjax-full'"),
    )

    check = diagnostics._explicit_mathjax_check(config, tmp_path)

    assert check.status == "fail"
    assert check.data["backend"] == "explicit-script"
    assert check.data["path"] == "tools/mathjax/tex2svg.js"
    assert "Cannot find module" in check.details[1]
    assert "Remove pdf_tex2svg_script" in check.details[1]

    def cached(_config, _root, *, component, required):
        assert component != "mathjax", "the JIT cache must not mask an explicit script"
        return DiagnosticResult(
            f"renderer.{component}", "Rendering toolchain", "pass", "healthy",
            data={"required": required},
        )

    monkeypatch.setattr(diagnostics, "_project_cached_runtime_check", cached)
    monkeypatch.setattr(
        diagnostics, "_system_weasyprint_check",
        lambda *_args, **_kwargs: DiagnosticResult(
            "renderer.weasyprint", "Rendering toolchain", "pass", "healthy"
        ),
    )
    monkeypatch.setattr(
        diagnostics, "_windows_cached_weasyprint_check",
        lambda *_args, **_kwargs: DiagnosticResult(
            "renderer.weasyprint", "Rendering toolchain", "pass", "healthy"
        ),
    )
    monkeypatch.setattr(
        diagnostics, "pdf_python_requirements_prepared", lambda *_args, **_kwargs: True
    )
    monkeypatch.setattr(
        diagnostics, "pdf_python_requirements_established", lambda *_args, **_kwargs: True
    )

    mathjax = next(
        item for item in diagnostics._renderer_checks(config, tmp_path)
        if item.id == "renderer.mathjax"
    )
    assert mathjax.status == "fail"
    assert mathjax.data["backend"] == "explicit-script"


def test_explicit_mathjax_diagnostic_reports_a_working_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _project(tmp_path, required=True)
    config.project["extra"]["pdf_tex2svg_script"] = "custom/mathjax.js"
    script = tmp_path / "custom" / "mathjax.js"
    script.parent.mkdir()
    script.write_text("// custom renderer\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(diagnostics, "cached_node", lambda *_args: tmp_path / "managed/node")
    def probe(node, selected_script):
        assert node == str(tmp_path / "managed/node")
        assert Path(selected_script) == script
        return SimpleNamespace(error=None)

    monkeypatch.setattr(diagnostics, "probe_mathjax", probe)

    check = diagnostics._explicit_mathjax_check(config, tmp_path)

    assert check.status == "pass"
    assert check.data["backend"] == "explicit-script"
    assert check.details == ("selected script: custom/mathjax.js",)


def test_explicit_mathjax_diagnostic_defers_cold_managed_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _project(tmp_path, required=True)
    script = tmp_path / "tex2svg.cjs"
    script.touch()
    config.project["extra"]["pdf_tex2svg_script"] = str(script)
    monkeypatch.setattr(diagnostics, "cached_node", lambda *_args: None)
    monkeypatch.setattr(
        diagnostics, "probe_mathjax", lambda *_args: pytest.fail("Node is not prepared")
    )

    checks = {check.id: check for check in diagnostics._renderer_checks(config, tmp_path)}

    pdf_config = diagnostics._pdf_configuration_check(config)
    assert pdf_config.status == "warn"
    assert pdf_config.data["legacy_settings"] == ["pdf_output"]
    for check_id in ("renderer.mathjax", "renderer.node"):
        assert checks[check_id].status == "warn"
        assert checks[check_id].data["deferred"] is True
    assert not (tmp_path / ".prodockit").exists()


def test_mermaid_diagnostic_reports_missing_project_cache(
    tmp_path: Path,
) -> None:
    check = diagnostics._project_cached_runtime_check(
        _project(tmp_path, required=True),
        tmp_path,
        component="mermaid",
        required=True,
    )

    assert check.status == "warn"
    assert check.summary == "Project-local Mermaid will be prepared on first use"
    assert any("pdk pdf --prepare mermaid" in detail for detail in check.details)
    assert check.data["backend"] == "project-cache"
    assert check.data["deferred"] is True


def test_windows_weasyprint_diagnostic_reports_a_healthy_project_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.pdf.runtime_store import PreparationResult

    prepared = PreparationResult(
        "weasyprint",
        tmp_path / ".prodockit/cache/pdf/weasyprint/70.0/windows-amd64/runtime",
        "70.0",
        "a" * 64,
        True,
    )

    class Store:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def active_for(self, descriptor):
            assert descriptor.component == "weasyprint"
            return prepared

        def active(self, component: str):
            assert component == "weasyprint"
            return prepared

    monkeypatch.setattr(diagnostics, "RuntimeStore", Store)
    monkeypatch.setattr(
        diagnostics,
        "current_runtime_environment",
        lambda: SimpleNamespace(
            system="windows",
            architecture="amd64",
            python_implementation="cpython",
            python_version="3.14",
            identity="windows:amd64:cpython:3.14",
        ),
    )
    monkeypatch.setattr(
        diagnostics,
        "probe_runtime",
        lambda path, *, render: "70.0" if path == prepared.path and not render else "wrong",
    )

    check = diagnostics._windows_cached_weasyprint_check(None, tmp_path, required=True)

    assert check.status == "pass"
    assert check.data["backend"] == "project-cache"
    assert check.data["version"] == "70.0"
    assert check.data["sha256"] == "a" * 64


def test_windows_weasyprint_diagnostic_does_not_prepare_a_missing_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Store:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def active_for(self, descriptor):
            assert descriptor.component == "weasyprint"
            return None

        def active(self, component: str):
            assert component == "weasyprint"
            return None

    monkeypatch.setattr(diagnostics, "RuntimeStore", Store)
    monkeypatch.setattr(
        diagnostics,
        "current_runtime_environment",
        lambda: SimpleNamespace(
            system="windows",
            architecture="amd64",
            python_implementation="cpython",
            python_version="3.14",
            identity="windows:amd64:cpython:3.14",
        ),
    )

    check = diagnostics._windows_cached_weasyprint_check(None, tmp_path, required=True)

    assert check.status == "warn"
    assert check.summary == "Project-local WeasyPrint will be prepared on first use"
    assert check.data["path"] is None
    assert check.data["deferred"] is True
    assert "pdk pdf --prepare weasyprint" in check.details[0]

    dry_run = diagnostics.build_repair_dry_run(
        DiagnosticReport("zensical.toml", str(tmp_path), False, (check,))
    )
    candidate = dry_run.candidates[0]
    assert candidate.id == "renderer.weasyprint.remediation"
    assert candidate.status == "manual"
    assert candidate.choices == ()
    assert "pdk pdf --prepare weasyprint" in candidate.remediation


@pytest.mark.parametrize("component", ["pandoc", "fonts", "mathjax", "mermaid"])
def test_project_runtime_diagnostic_is_read_only_when_cache_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, component: str
) -> None:
    class Store:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def active_for(self, descriptor):
            assert descriptor.component == component
            return None

        def active(self, selected: str):
            assert selected == component
            return None

    monkeypatch.setattr(diagnostics, "RuntimeStore", Store)

    check = diagnostics._project_cached_runtime_check(
        None, tmp_path, component=component, required=True
    )

    labels = {
        "pandoc": "Pandoc",
        "fonts": "PDF fonts",
        "mathjax": "MathJax",
        "mermaid": "Mermaid",
    }
    assert check.status == "warn"
    assert check.summary == f"Project-local {labels[component]} will be prepared on first use"
    assert check.data["backend"] == "project-cache"
    assert any(f"pdk pdf --prepare {component}" in detail for detail in check.details)
    candidate = diagnostics.build_repair_dry_run(
        DiagnosticReport("zensical.toml", str(tmp_path), False, (check,))
    ).candidates[0]
    assert candidate.status == "manual"
    assert not candidate.choices
    assert f"pdk pdf --prepare {component}" in candidate.remediation


def test_required_incompatible_project_runtime_remains_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.pdf.runtime_store import PreparationResult

    incompatible = PreparationResult(
        "mermaid", tmp_path / ".prodockit/cache/pdf/mermaid/old/runtime", "old", "a" * 64, True
    )

    class Store:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def active_for(self, descriptor):
            assert descriptor.component == "mermaid"
            return None

        def active(self, component: str):
            assert component == "mermaid"
            return incompatible

    monkeypatch.setattr(diagnostics, "RuntimeStore", Store)

    check = diagnostics._project_cached_runtime_check(
        None, tmp_path, component="mermaid", required=True
    )

    assert check.status == "fail"
    assert check.summary == "Project-local Mermaid is not prepared but is required by this project"
    assert "different version or environment" in check.details[0]
    assert check.data["deferred"] is False


def test_bibliography_configuration_requires_project_pandoc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = ProjectConfig(
        tmp_path / "zensical.toml",
        {"site_name": "Bibliography"},
        (),
        {"prodockit.bibliography": {"bib_file": "refs.bib"}},
    )
    monkeypatch.setattr(
        diagnostics,
        "_project_cached_runtime_check",
        lambda _config, _root, *, component, required: DiagnosticResult(
            f"renderer.{component}",
            "Rendering toolchain",
            "warn",
            component,
            (),
            {"required": required},
        ),
    )

    checks = diagnostics._renderer_checks(config, tmp_path)
    pandoc = next(check for check in checks if check.id == "renderer.pandoc")
    fonts = next(check for check in checks if check.id == "renderer.fonts")

    assert pandoc.data["required"] is True
    assert fonts.data["required"] is False


def test_windows_arm64_diagnostics_require_pandoc_but_warn_for_local_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(
        "A citation [@example].\n\n```mermaid\ngraph LR\n  A --> B\n```\n\n$a^2$\n",
        encoding="utf-8",
    )
    config = ProjectConfig(
        tmp_path / "zensical.toml",
        {"extra": {"pdf_output": "site/document.pdf"}},
        (),
        {
            "prodockit.bibliography": {"bib_file": "refs.bib"},
            "pymdownx.superfences": {"custom_fences": [{"name": "mermaid"}]},
            "pymdownx.arithmatex": {},
        },
    )
    monkeypatch.setattr(
        diagnostics,
        "current_runtime_environment",
        lambda: RuntimeEnvironment("windows", "arm64", "cpython", "3.14"),
    )
    monkeypatch.setattr(diagnostics.sys, "platform", "win32")
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name, **_kwargs: diagnostics.CommandInfo(name, None, None, "not found"),
    )

    checks = diagnostics._renderer_checks(config, tmp_path)
    by_id = {check.id: check for check in checks}

    assert not [check for check in checks if check.status == "fail"]
    assert by_id["renderer.pandoc"].data["required"] is True
    for check_id in (
        "renderer.fonts",
        "renderer.mermaid",
        "renderer.mathjax",
        "renderer.weasyprint",
    ):
        assert by_id[check_id].status == "warn"
        assert by_id[check_id].data["required"] is False
        assert by_id[check_id].data["unsupported_local_pdf"] is True
        assert "GitLab pipeline" in by_id[check_id].details[0]
    assert by_id["renderer.node"].data["required"] is False


def test_mermaid_diagnostic_accepts_a_healthy_project_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.pdf.runtime_store import PreparationResult

    prepared = PreparationResult(
        "mermaid", tmp_path / ".prodockit/cache/pdf/mermaid", "0.9.5", "a" * 64, True
    )

    class Store:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def active_for(self, descriptor):
            assert descriptor.component == "mermaid"
            return prepared

        def active(self, component: str):
            assert component == "mermaid"
            return prepared

    monkeypatch.setattr(diagnostics, "RuntimeStore", Store)
    monkeypatch.setattr(diagnostics, "probe_mermaid_runtime", lambda path: None)

    check = diagnostics._project_cached_runtime_check(
        _project(tmp_path, required=True), tmp_path, component="mermaid", required=True
    )

    assert check.status == "pass"
    assert check.summary == "Project-local Mermaid 0.9.5 is healthy"
    assert check.data["backend"] == "project-cache"


def test_mathjax_diagnostic_rejects_a_cached_runtime_that_cannot_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.pdf.runtime_store import PreparationResult, RuntimeStoreError

    prepared = PreparationResult(
        "mathjax", tmp_path / ".prodockit/cache/pdf/mathjax", "4.1.3", "b" * 64, True
    )

    class Store:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def active_for(self, descriptor):
            assert descriptor.component == "mathjax"
            return prepared

        def active(self, component: str):
            assert component == "mathjax"
            return prepared

    def failed_probe(_path: Path, *, node: str) -> str:
        assert node == str(tmp_path / "node")
        raise RuntimeStoreError("Cannot render expression")

    monkeypatch.setattr(diagnostics, "RuntimeStore", Store)
    monkeypatch.setattr(diagnostics, "cached_node", lambda *_args: tmp_path / "node")
    monkeypatch.setattr(diagnostics, "probe_mathjax_runtime", failed_probe)

    check = diagnostics._project_cached_runtime_check(
        _project(tmp_path, required=True), tmp_path, component="mathjax", required=True
    )

    assert check.status == "fail"
    assert check.summary == "Project-local MathJax failed its health check"
    assert any("Cannot render expression" in detail for detail in check.details)


def test_production_renderer_diagnostics_exclude_browser_and_npm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, None, None, "not found"),
    )
    checks = diagnostics._renderer_checks(_project(tmp_path, required=False), tmp_path)
    ids = {check.id for check in checks}

    assert "renderer.browser" not in ids
    assert "renderer.npm" not in ids
def test_diag_json_is_stable_and_failures_set_the_exit_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport(
        config_file="zensical.toml",
        project_root=".",
        online=False,
        checks=(
            DiagnosticResult(
                "project.configuration", "Project configuration and inputs", "fail", "broken"
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)

    result = CliRunner().invoke(main, ["diag", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["schema_version"] == 2
    assert payload["status"] == "fail"
    assert payload["summary"] == {"fail": 1, "pass": 0, "warn": 0}
    assert payload["checks"][0]["repair"]["disposition"] == "ambiguous"


def test_configuration_diagnostic_rejects_duplicate_yaml_mapping_keys(
    tmp_path: Path,
) -> None:
    path = tmp_path / "zensical.yml"
    path.write_text(
        "site_name: First title\nsite_name: Second title\ndocs_dir: docs\n",
        encoding="utf-8",
    )

    config, check = diagnostics._configuration_check(path)

    assert config is None
    assert check.status == "fail"
    assert any("duplicate key 'site_name'" in detail for detail in check.details)


def test_every_diagnostic_has_one_registered_repair_disposition() -> None:
    assert set(diagnostics.REPAIR_REGISTRY) == diagnostics.DIAGNOSTIC_IDS
    with pytest.raises(ValueError, match="no registered repair disposition"):
        DiagnosticResult("future.unclassified", "Future", "warn", "not registered")


def test_repair_choice_requires_one_operation_and_one_default() -> None:
    with pytest.raises(ValueError, match="exactly one command or internal operation"):
        diagnostics.RepairChoice("broken", "Broken")
    with pytest.raises(ValueError, match="exactly one default"):
        diagnostics.RepairCandidate(
            "example",
            "dependencies.pins",
            "ambiguous",
            "available",
            "Example",
            "Example",
            "Example",
            (
                diagnostics.RepairChoice("one", "One", command_argv=("pdk", "pins", "--check")),
                diagnostics.RepairChoice("two", "Two", internal_operation="no-op"),
            ),
        )


def test_dry_run_lists_each_pin_choice_without_selecting_one() -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        False,
        (
            DiagnosticResult(
                "dependencies.pins",
                "Dependency and managed-file consistency",
                "fail",
                "zensical declarations disagree",
                data={
                    "inconsistent": ["zensical"],
                    "updates": [],
                    "packages": [
                        {
                            "package": "zensical",
                            "versions": ["0.0.57", "0.0.58"],
                            "latest": None,
                            "sites": [
                                {
                                    "path": "pyproject.toml",
                                    "line": 10,
                                    "operator": ">=",
                                    "version": "0.0.57",
                                    "kind": "pip",
                                },
                                {
                                    "path": ".github/workflows/docs.yml",
                                    "line": 20,
                                    "operator": "==",
                                    "version": "0.0.58",
                                    "kind": "pip",
                                },
                            ],
                        }
                    ],
                },
            ),
        ),
    )

    dry_run = diagnostics.build_repair_dry_run(report)

    candidate = dry_run.candidates[0]
    assert candidate.status == "available"
    assert candidate.disposition == "confirmable"
    assert [choice.id for choice in candidate.choices] == [
        "align-zensical-0.0.58",
        "leave-unchanged",
    ]
    assert candidate.choices[0].command_argv == (
        "pdk",
        "pins",
        "--set",
        "zensical=0.0.58",
    )
    assert candidate.choices[-1].default
    assert all(choice.id != "selected" for choice in candidate.choices)


def test_independent_project_repairs_never_use_template_sync() -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        True,
        (
            DiagnosticResult(
                "project.configuration",
                "Project configuration and inputs",
                "fail",
                "Prodockit integration is incomplete",
            ),
            DiagnosticResult("renderer.node", "Rendering toolchain", "pass", "Node is available"),
            DiagnosticResult(
                "renderer.mermaid",
                "Rendering toolchain",
                "fail",
                "Mermaid is required",
                data={"repair_refusal": None},
            ),
            DiagnosticResult(
                "renderer.mathjax",
                "Rendering toolchain",
                "fail",
                "MathJax is required",
                data={"repair_refusal": None},
            ),
            DiagnosticResult(
                "repository.template-metadata",
                "Repository and template maintenance",
                "fail",
                "Template metadata is invalid",
            ),
        ),
    )

    dry_run = diagnostics.build_repair_dry_run(report)
    operations = [
        choice.internal_operation
        for candidate in dry_run.candidates
        for choice in candidate.choices
        if choice.internal_operation is not None
    ]

    assert "renderer.mermaid.install-locked" not in operations
    assert "renderer.mathjax.install-locked" not in operations
    mathjax = next(
        candidate
        for candidate in dry_run.candidates
        if candidate.check_id == "renderer.mathjax"
    )
    assert "pdk pdf --prepare mathjax" in mathjax.remediation
    assert not any(operation and "template-sync" in operation for operation in operations)
    template = next(
        candidate
        for candidate in dry_run.candidates
        if candidate.check_id == "repository.template-metadata"
    )
    assert template.status == "refused"
    assert template.disposition == "prohibited"
    assert not template.choices


def test_weasyprint_import_banner_never_corrupts_diagnostic_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        diagnostics,
        "_probe_weasyprint_import",
        lambda *_args: subprocess.CompletedProcess(
            [],
            1,
            "third-party stdout banner",
            "third-party stderr banner\nnative library unavailable",
        ),
    )
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, None, None, "not found"),
    )
    monkeypatch.setattr(diagnostics.shutil, "which", lambda _name: None)

    checks = diagnostics._renderer_checks(None, tmp_path)

    assert next(check for check in checks if check.id == "renderer.weasyprint").status == "warn"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


@pytest.mark.parametrize(
    ("platform", "repair"),
    [
        (
            "darwin",
            'brew install pango`',
        ),
        (
            "linux",
            "sudo apt install -y libpango-1.0-0 libpangoft2-1.0-0 "
            "libharfbuzz-subset0",
        ),
    ],
)
def test_weasyprint_missing_native_library_has_a_concise_platform_repair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    repair: str,
) -> None:
    banner = (
        "WeasyPrint could not import some external libraries. Please carefully follow "
        "the installation steps before reporting an issue:\n" + "detail\n" * 40
    )
    monkeypatch.setattr(diagnostics.sys, "platform", platform)
    monkeypatch.setattr(
        diagnostics,
        "_probe_weasyprint_import",
        lambda *_args: subprocess.CompletedProcess(
            [],
            1,
            "",
            banner + "OSError: cannot load library 'libgobject-2.0-0'",
        ),
    )

    result = diagnostics._system_weasyprint_check(
        tmp_path,
        required=True,
        retry_reporter=None,
    )

    assert result.status == "fail"
    assert repair in result.details[0]
    assert "pdk diag" in result.details[0]
    assert "Please carefully follow" not in result.details[0]
    assert len(result.details[0].splitlines()) == 1


def test_weasyprint_timeout_reports_bounded_probe_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.weasyprint_probe import ProbeAttempt, ProbeResult

    attempts = (
        ProbeAttempt("Python import", 60.0, 60.0, None, True),
        ProbeAttempt("WeasyPrint command", 60.0, 60.0, None, True),
    )
    monkeypatch.setattr(
        diagnostics,
        "_probe_weasyprint_import",
        lambda *_args: ProbeResult(
            None,
            attempts,
            "WeasyPrint health check timed out after 2 bounded attempts",
        ),
    )
    monkeypatch.setattr(
        diagnostics,
        "_command",
        lambda name: diagnostics.CommandInfo(name, None, None, "not found"),
    )
    monkeypatch.setattr(diagnostics.shutil, "which", lambda _name: None)

    result = diagnostics._system_weasyprint_check(
        tmp_path,
        required=True,
        retry_reporter=None,
    )

    assert result.status == "fail"
    assert "2 bounded attempts" in " ".join(result.details)
    assert result.data["health_probe"]["attempts"] == [
        attempt.as_dict() for attempt in attempts
    ]


def test_diag_dry_run_is_structured_read_only_and_filterable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        False,
        (
            DiagnosticResult(
                "dependencies.shared-files",
                "Dependency and managed-file consistency",
                "fail",
                "one managed file has drifted",
                data={
                    "declared": 1,
                    "drifted": 1,
                    "drifted_files": [{"path": "docs/stylesheets/pdk.css", "status": "different"}],
                },
            ),
            DiagnosticResult("renderer.node", "Rendering toolchain", "warn", "Node missing"),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)
    monkeypatch.setattr(
        diagnostics,
        "repair_distribution_metadata",
        lambda _root: pytest.fail("dry-run invoked a mutating repair"),
    )

    result = CliRunner().invoke(
        main,
        ["diag", "--dry-run", "--apply-check", "dependencies.shared-files", "--json"],
    )

    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["schema_version"] == 2
    assert payload["dry_run"]["mutated"] is False
    assert payload["dry_run"]["selected_checks"] == ["dependencies.shared-files"]
    assert len(payload["dry_run"]["candidates"]) == 1
    candidate = payload["dry_run"]["candidates"][0]
    assert candidate["status"] == "available"
    assert candidate["choices"][0]["command_argv"] == [
        "pdk",
        "shared-files",
        "--verbose",
    ]
    assert candidate["choices"][1]["internal_operation"] == ("dependencies.shared-files.apply")
    assert candidate["choices"][1]["warning_severity"] == "warning"
    assert "replaces existing managed file bytes" in candidate["choices"][1]["warning"]
    assert "Apply this repair?" not in result.output


def test_diag_dry_run_text_says_commands_could_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        False,
        (
            DiagnosticResult(
                "renderer.mermaid",
                "Rendering toolchain",
                "fail",
                "Mermaid is required",
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)

    result = CliRunner().invoke(main, ["diag", "--dry-run"])

    assert result.exit_code == 1
    assert "nothing will be changed" in result.output
    assert "pdk pdf --prepare mermaid" in result.output
    assert "MANUAL — manual" in result.output
    assert "Apply this repair?" not in result.output


def test_diag_repair_output_uses_bootstrap_phases_stages_and_colours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        False,
        (
            DiagnosticResult(
                "renderer.mermaid",
                "Rendering toolchain",
                "fail",
                "Mermaid is required",
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)

    result = CliRunner().invoke(main, ["diag", "--dry-run"], color=True)

    assert "Phase 1/2 — Inspect and plan" in result.output
    assert "Activity [1/1] renderer.mermaid" in result.output
    assert "Phase 2/2 — Summary" in result.output
    assert "\x1b[94m" in result.output  # bootstrap bright-blue phase boundary
    assert "\x1b[34m" in result.output  # bootstrap blue activity boundary
    assert "\x1b[95m" in result.output  # prohibited repair styling


def test_diag_rejects_incompatible_or_unknown_dry_run_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport("zensical.toml", ".", False, ())
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)

    incompatible = CliRunner().invoke(main, ["diag", "--dry-run", "--apply"])
    unscoped = CliRunner().invoke(main, ["diag", "--apply-check", "installation.metadata"])
    unknown = CliRunner().invoke(main, ["diag", "--dry-run", "--apply-check", "future.unknown"])

    assert incompatible.exit_code == 2
    assert "mutually exclusive" in incompatible.output
    assert unscoped.exit_code == 2
    assert "requires --dry-run or --apply" in unscoped.output
    assert unknown.exit_code == 2
    assert "unknown diagnostic check ID" in unknown.output


def test_diag_help_uses_apply_and_hides_legacy_fix_aliases() -> None:
    result = CliRunner().invoke(main, ["diag", "--help"])

    assert result.exit_code == 0, result.output
    assert "--apply" in result.output
    assert "--apply-check CHECK_ID" in result.output
    assert "--fix" not in result.output


def test_diag_legacy_fix_aliases_remain_compatible(monkeypatch: pytest.MonkeyPatch) -> None:
    report = DiagnosticReport("zensical.toml", ".", False, ())
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)
    monkeypatch.setattr("prodockit.cli._is_interactive", lambda: True)

    result = CliRunner().invoke(
        main,
        ["diag", "--fix", "--fix-check", "installation.metadata", "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["repair"]["status"] == "declined"
    assert [action["check_id"] for action in payload["repair"]["actions"]] == [
        "installation.metadata"
    ]


def test_diag_warnings_do_not_set_a_failure_exit_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport(
        config_file="zensical.toml",
        project_root=".",
        online=False,
        checks=(
            DiagnosticResult(
                "renderer.node", "Rendering toolchain", "warn", "optional Node missing"
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)

    result = CliRunner().invoke(main, ["diag"])

    assert result.exit_code == 0
    assert "Result: WARN" in result.output


def test_diag_fix_reports_the_scoped_repair_and_reruns_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = DiagnosticReport(
        config_file="zensical.toml",
        project_root=".",
        online=False,
        checks=(
            DiagnosticResult(
                "installation.metadata",
                "Environment and installation",
                "warn",
                "Duplicate distribution metadata found",
                data={
                    "fix_candidates": ["prodockit"],
                    "repair_paths": [".venv/lib/site-packages/prodockit-0.41.0.dist-info"],
                    "repair_fingerprint": "before-fingerprint",
                },
            ),
        ),
    )
    after = DiagnosticReport(
        config_file="zensical.toml",
        project_root=".",
        online=False,
        checks=(
            DiagnosticResult(
                "installation.metadata",
                "Environment and installation",
                "pass",
                "Distribution metadata is readable and unique",
            ),
        ),
    )
    calls = 0

    def inspect(*_args: object, **_kwargs: object) -> DiagnosticReport:
        nonlocal calls
        calls += 1
        return before if calls == 1 else after

    monkeypatch.setattr(diagnostics, "inspect", inspect)
    monkeypatch.setattr(
        diagnostics,
        "repair_distribution_metadata",
        lambda _root, **_kwargs: diagnostics.MetadataRepairResult(
            "repaired",
            (".venv/lib/site-packages/prodockit-0.41.0.dist-info",),
            ".venv/.prodockit-quarantine/diagnostics/run",
            ".venv/.prodockit-quarantine/diagnostics/run/manifest.json",
        ),
    )
    monkeypatch.setattr("prodockit.cli._is_interactive", lambda: True)

    result = CliRunner().invoke(main, ["diag", "--apply", "--json"], input="1\ny\n")

    assert result.exit_code == 0, result.output
    assert calls == 2
    payload = json.loads(result.stdout)
    assert payload["before"]["status"] == "warn"
    assert payload["after"]["status"] == "pass"
    assert payload["repair"]["status"] == "repaired"
    assert payload["repair"]["actions"][0]["status"] == "applied"
    assert payload["repair"]["actions"][0]["confirmation"] == "y"
    assert payload["repair"]["actions"][0]["changed"] == [
        ".venv/lib/site-packages/prodockit-0.41.0.dist-info"
    ]
    assert "Apply this repair? [y/N]:" in result.stderr
    assert "WARNING:" in result.stderr


@pytest.mark.parametrize("answer", ["", "n\n", "yes\n", "YEs\n", "x\n"])
def test_diag_fix_requires_an_exact_single_character_y_for_each_action(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        False,
        (
            DiagnosticResult(
                "installation.metadata",
                "Environment and installation",
                "warn",
                "Duplicate distribution metadata found",
                data={
                    "fix_candidates": ["prodockit"],
                    "repair_paths": [".venv/lib/site-packages/prodockit-0.41.0.dist-info"],
                    "repair_fingerprint": "before-fingerprint",
                },
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)
    monkeypatch.setattr("prodockit.cli._is_interactive", lambda: True)
    monkeypatch.setattr(
        diagnostics,
        "repair_distribution_metadata",
        lambda _root, **_kwargs: pytest.fail("a declined repair mutated the environment"),
    )

    result = CliRunner().invoke(main, ["diag", "--apply", "--json"], input="1\n" + answer)

    payload = json.loads(result.stdout)
    assert payload["repair"]["status"] == "declined"
    assert payload["repair"]["actions"][0]["status"] == "declined"
    assert not Path(".prodockit-quarantine").exists()


def test_diag_fix_refuses_redirected_input_before_inspection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        diagnostics,
        "inspect",
        lambda *_args, **_kwargs: pytest.fail("non-interactive fix inspected after refusal"),
    )

    result = CliRunner().invoke(main, ["diag", "--apply"])

    assert result.exit_code == 1
    assert "requires an interactive terminal" in result.output
    assert "--dry-run --json" in result.output


def test_stage3_choices_and_confirmations_are_separate_for_each_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        False,
        (
            DiagnosticResult(
                "dependencies.shared-files",
                "Dependency and managed-file consistency",
                "fail",
                "one managed file differs",
                data={
                    "drifted": 1,
                    "drifted_files": [
                        {
                            "path": "docs/stylesheets/pdk.css",
                            "status": "different",
                            "actual_sha256": "old",
                            "expected_sha256": "new",
                        }
                    ],
                },
            ),
            DiagnosticResult(
                "dependencies.pins",
                "Dependency and managed-file consistency",
                "fail",
                "zensical declarations disagree",
                data={
                    "packages": [
                        {
                            "package": "zensical",
                            "versions": ["0.0.57", "0.0.58"],
                            "latest": None,
                            "fingerprint": "pins-before",
                            "sites": [
                                {
                                    "path": "pyproject.toml",
                                    "line": 1,
                                    "operator": ">=",
                                    "version": "0.0.57",
                                    "kind": "pip",
                                },
                                {
                                    "path": ".github/workflows/docs.yml",
                                    "line": 1,
                                    "operator": "==",
                                    "version": "0.0.58",
                                    "kind": "pip",
                                },
                            ],
                        }
                    ]
                },
            ),
        ),
    )
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)
    monkeypatch.setattr("prodockit.cli._is_interactive", lambda: True)
    monkeypatch.setattr(
        diagnostics,
        "repair_shared_file",
        lambda *_args, **_kwargs: diagnostics.RepairApplyResult(
            "applied",
            ("docs/stylesheets/pdk.css",),
            ".prodockit-quarantine/diagnostics/shared",
            ".prodockit-quarantine/diagnostics/shared/manifest.json",
        ),
    )
    monkeypatch.setattr(
        diagnostics,
        "repair_pin_declarations",
        lambda *_args, **_kwargs: pytest.fail(
            "selecting a pin choice without confirming applied it"
        ),
    )

    result = CliRunner().invoke(
        main,
        ["diag", "--apply", "--json"],
        input="2\ny\n1\nn\n",
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    actions = [
        action for action in payload["repair"]["actions"] if action["status"] != "not-needed"
    ]
    assert [action["selected_choice"] for action in actions] == [
        "replace-installed-shared-file",
        "align-zensical-0.0.58",
    ]
    assert [action["status"] for action in actions] == ["applied", "declined"]
    assert result.stderr.count("Apply this repair? [y/N]:") == 2
    assert result.stderr.count("WARNING:") >= 2


def test_diag_without_fix_never_invokes_the_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = DiagnosticReport("zensical.toml", ".", False, ())
    monkeypatch.setattr(diagnostics, "inspect", lambda *_args, **_kwargs: report)
    monkeypatch.setattr(
        diagnostics,
        "repair_distribution_metadata",
        lambda _root: pytest.fail("read-only diagnostics invoked the repair"),
    )

    result = CliRunner().invoke(main, ["diag"])

    assert result.exit_code == 0, result.output


def test_diag_does_not_change_project_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "zensical.toml"
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text("# Example\n", encoding="utf-8")
    config.write_text(
        '[project]\nsite_name = "Example"\ndocs_dir = "docs"\nnav = [{Home = "index.md"}]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(diagnostics, "_environment_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_installation_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_pin_checks", lambda _root, _online: [])
    monkeypatch.setattr(
        diagnostics, "_renderer_checks", lambda _config, _root, **_kwargs: []
    )
    monkeypatch.setattr(diagnostics, "_repository_checks", lambda _root, _online: [])
    before = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }

    diagnostics.inspect(config)

    after = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_diag_has_a_named_utf8_check_with_all_affected_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "zensical.toml"
    docs = tmp_path / "docs"
    docs.mkdir()
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    (docs / "first.md").write_bytes(b"line one\ninvalid \xff\n")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "docs.yml").write_bytes(b"name: \xfe\n")
    monkeypatch.setattr(diagnostics, "_environment_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_installation_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_pin_checks", lambda _root, _online: [])
    monkeypatch.setattr(diagnostics, "_renderer_checks", lambda _config, _root: [])
    monkeypatch.setattr(diagnostics, "_repository_checks", lambda _root, _online: [])
    monkeypatch.setattr(diagnostics, "_adopt_readiness_checks", lambda *_args, **_kwargs: [])

    report = diagnostics.inspect(config)

    check = next(item for item in report.checks if item.id == "project.text-encoding")
    assert check.status == "fail"
    assert check.summary == "2 text encoding problem(s) found"
    assert check.details[:2] == (
        ".github/workflows/docs.yml:1:7: invalid UTF-8 byte sequence",
        "docs/first.md:2:9: invalid UTF-8 byte sequence",
    )
    configuration = next(item for item in report.checks if item.id == "project.configuration")
    assert not any("invalid UTF-8" in detail for detail in configuration.details)


def test_diag_reports_untrimmed_jinja_table_controls_without_mutating_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "zensical.toml"
    docs = tmp_path / "docs"
    docs.mkdir()
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    page = docs / "table.md"
    source = (
        "| A | B |\n|---|---|\n| 1 | 2 |\n"
        "{% if show_extra %}\n| 3 | 4 |\n{% endif %}\n| 5 | 6 |\n"
    )
    page.write_text(source, encoding="utf-8")
    monkeypatch.setattr(diagnostics, "_environment_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_installation_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_pin_checks", lambda _root, _online: [])
    monkeypatch.setattr(diagnostics, "_renderer_checks", lambda _config, _root, **_kwargs: [])
    monkeypatch.setattr(diagnostics, "_repository_checks", lambda _root, _online: [])
    monkeypatch.setattr(diagnostics, "_adopt_readiness_checks", lambda *_args, **_kwargs: [])

    report = diagnostics.inspect(config)
    check = next(item for item in report.checks if item.id == "project.jinja-table")
    assert check.status == "fail"
    assert check.data["problem_count"] == 2
    assert check.details[0].startswith("docs/table.md:4:")
    assert check.details[1].startswith("docs/table.md:6:")
    assert page.read_text(encoding="utf-8") == source

    page.write_text(source.replace("%}", "-%}"), encoding="utf-8")
    fixed = diagnostics._jinja_table_check(tmp_path, config, docs)
    assert fixed.status == "pass"


def test_diag_reports_invalid_active_config_location_only_once(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_bytes(b'[project]\nsite_name = "\xff"\n')

    _loaded, configuration = diagnostics._configuration_check(config)
    encoding = diagnostics._text_encoding_check(tmp_path, config, tmp_path / "docs")

    assert encoding.details[0] == (
        "zensical.toml:2:14: invalid UTF-8 byte sequence"
    )
    assert not any("zensical.toml:" in detail for detail in configuration.details)


def test_diag_cli_reports_invalid_markdown_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "zensical.toml"
    docs = tmp_path / "docs"
    docs.mkdir()
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    (docs / "bad.md").write_bytes(b"first\ninvalid \xff\n")
    monkeypatch.setattr(diagnostics, "_environment_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_installation_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_pin_checks", lambda _root, _online: [])
    monkeypatch.setattr(
        diagnostics, "_renderer_checks", lambda _config, _root, **_kwargs: []
    )
    monkeypatch.setattr(diagnostics, "_repository_checks", lambda _root, _online: [])
    monkeypatch.setattr(diagnostics, "_adopt_readiness_checks", lambda *_args, **_kwargs: [])

    result = CliRunner().invoke(main, ["diag", "-f", str(config)])

    assert result.exit_code == 1
    assert "FAIL 2 text encoding problem(s) found" not in result.output
    assert "FAIL 1 text encoding problem(s) found" in result.output
    assert "docs/bad.md:2:9: invalid UTF-8 byte sequence" in result.output
    assert "Traceback" not in result.output


def test_pdk_diag_reports_local_assets_omitted_from_zensical_toml(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    stylesheet = tmp_path / "docs/stylesheets/unused.css"
    script = tmp_path / "docs/javascripts/unused.js"
    stylesheet.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    stylesheet.write_text("", encoding="utf-8")
    script.write_text("", encoding="utf-8")

    _loaded, check = diagnostics._configuration_check(config)

    assert check.status == "fail"
    assert any("docs/stylesheets/unused.css" in detail for detail in check.details)
    assert any("docs/javascripts/unused.js" in detail for detail in check.details)


def test_pdk_diag_reports_a_missing_bibliography_file(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text(
        '[project]\nsite_name = "Example"\n'
        '[project.markdown_extensions."prodockit.bibliography"]\n'
        'bib_file = "references.bib"\n',
        encoding="utf-8",
    )

    _loaded, check = diagnostics._configuration_check(config)

    assert check.status == "fail"
    assert any(
        'project.markdown_extensions."prodockit.bibliography".bib_file' in detail
        and "file does not exist: references.bib" in detail
        for detail in check.details
    )


def test_pdk_diag_ignores_reference_syntax_in_indented_code(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(
        "# Page\n\n    Example: \\ref{target}.\n", encoding="utf-8"
    )

    _loaded, check = diagnostics._configuration_check(config)

    assert check.status == "pass"
    assert not any("prodockit.refs is not enabled" in detail for detail in check.details)


def test_stage5_repairs_unique_setting_typo_without_losing_comments(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text(
        '[project]\nsite_name = "Example" # author comment\n\n'
        '[project.extra]\npdf_magin_left = "3cm" # retain me\n',
        encoding="utf-8",
    )
    _loaded, check = diagnostics._configuration_check(config)
    problem = check.data["repairable_problems"][0]

    result = diagnostics.repair_project_configuration(
        tmp_path,
        problem,
        expected_fingerprint=check.data["repair_fingerprint"],
        timestamp="stage5-rename",
    )

    source = config.read_text(encoding="utf-8")
    assert result.status == "applied"
    assert 'pdf_margin_left = "3cm" # retain me' in source
    assert 'site_name = "Example" # author comment' in source


def test_stage5_moves_obsolete_index_setting_losslessly(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text(
        '[project]\nsite_name = "Example"\n\n'
        "[project.extra]\npdf_include_index = true # retain me\n",
        encoding="utf-8",
    )
    _loaded, check = diagnostics._configuration_check(config)
    problem = check.data["repairable_problems"][0]

    diagnostics.repair_project_configuration(
        tmp_path,
        problem,
        expected_fingerprint=check.data["repair_fingerprint"],
        timestamp="stage5-obsolete",
    )

    source = config.read_text(encoding="utf-8")
    assert "pdf_include_index" not in source
    assert '[project.markdown_extensions."prodockit.index"]' in source
    assert "include = true # retain me" in source


def test_stage5_enables_only_extension_proved_by_author_syntax(tmp_path: Path) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text("See \\ref{target}.\n", encoding="utf-8")
    _loaded, check = diagnostics._configuration_check(config)
    problem = next(
        item
        for item in check.data["repairable_problems"]
        if item["operation"] == "enable-extension"
    )

    diagnostics.repair_project_configuration(
        tmp_path,
        problem,
        expected_fingerprint=check.data["repair_fingerprint"],
        timestamp="stage5-extension",
    )

    assert '[project.markdown_extensions."prodockit.refs"]' in config.read_text(encoding="utf-8")


def test_stage5_refuses_yaml_and_unknown_local_assets(tmp_path: Path) -> None:
    yaml_config = tmp_path / "zensical.yml"
    yaml_config.write_text("site_name: Example\n", encoding="utf-8")
    docs = tmp_path / "docs" / "stylesheets"
    docs.mkdir(parents=True)
    (docs / "author.css").write_text("/* mine */\n", encoding="utf-8")

    _loaded, check = diagnostics._configuration_check(yaml_config)

    assert check.data["repairable_problems"] == []


def test_mermaid_runtime_failures_point_to_explicit_cache_preparation() -> None:
    report = DiagnosticReport(
        "zensical.toml",
        ".",
        True,
        (
            DiagnosticResult(
                "renderer.mermaid",
                "Rendering toolchain",
                "fail",
                "Standalone Mermaid runtime is unavailable",
            ),
        ),
    )

    candidate = diagnostics.build_repair_dry_run(report).candidates[0]

    assert candidate.status == "manual"
    assert candidate.disposition == "manual"
    assert candidate.choices == ()
    assert "pdk pdf --prepare mermaid" in candidate.remediation










def test_one_unreadable_area_does_not_prevent_the_remaining_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "zensical.toml"
    config.write_text('[project]\nsite_name = "Example"\n', encoding="utf-8")
    reached_repository = False
    monkeypatch.setattr(diagnostics, "_environment_checks", lambda _root: [])
    monkeypatch.setattr(diagnostics, "_installation_checks", lambda _root: [])
    monkeypatch.setattr(
        diagnostics,
        "_pin_checks",
        lambda _root, _online: (_ for _ in ()).throw(OSError("cannot read pins")),
    )
    monkeypatch.setattr(diagnostics, "_renderer_checks", lambda _config, _root: [])

    def repository(_root: Path, _online: bool) -> list[DiagnosticResult]:
        nonlocal reached_repository
        reached_repository = True
        return []

    monkeypatch.setattr(diagnostics, "_repository_checks", repository)

    report = diagnostics.inspect(config)

    assert reached_repository
    failure = next(check for check in report.checks if check.id == "dependencies.inspection")
    assert failure.status == "fail"
    assert failure.details == ("cannot read pins",)


def test_pins_warn_when_declarations_are_outside_installed_supported_combination(
    tmp_path: Path,
) -> None:
    (tmp_path / "requirements.txt").write_text("zensical==0.0.58\n", encoding="utf-8")

    check = diagnostics._pin_checks(tmp_path, online=False)[0]

    assert check.id == "dependencies.pins"
    assert check.status == "warn"
    assert "outside the supported combination" in check.summary
    assert "supported with installed prodockit" in check.details[0]
    assert "run `pdk pins` and accept the tested default" in check.details[0]
    assert check.data["supported_mismatches"] == ["zensical"]


def test_supported_combination_warning_is_manual_not_a_diag_fix(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("weasyprint==68.0\n", encoding="utf-8")
    check = diagnostics._pin_checks(tmp_path, online=False)[0]

    dry_run = diagnostics.build_repair_dry_run(
        DiagnosticReport("zensical.toml", str(tmp_path), False, (check,))
    )

    candidate = next(
        item
        for item in dry_run.candidates
        if item.id == "dependencies.pins.restore-supported-combination"
    )
    assert candidate.status == "manual"
    assert candidate.choices == ()
    assert "Run `pdk pins`" in candidate.remediation






def test_author_guide_documents_every_stable_check_id() -> None:
    guide = (
        Path(__file__).resolve().parent.parent / "docs" / "devcons" / "diagnostics.md"
    ).read_text(encoding="utf-8")
    check_ids = {
        "environment.python",
        "environment.interpreters",
        "environment.virtual-env",
        "environment.inspection",
        "installation.commands",
        "installation.dependencies",
        "installation.metadata",
        "installation.inspection",
        "project.configuration",
        "project.text-encoding",
        "project.jinja-table",
        "dependencies.pins",
        "dependencies.shared-files",
        "dependencies.inspection",
        "renderer.pandoc",
        "renderer.weasyprint",
        "renderer.node",
        "renderer.mermaid",
        "renderer.mathjax",
        "renderer.inspection",
        "repository.git",
        "repository.template-metadata",
        "repository.template-update",
        "maintenance.adopt-readiness",
        "repository.inspection",
    }

    assert not {check_id for check_id in check_ids if f"`{check_id}`" not in guide}
