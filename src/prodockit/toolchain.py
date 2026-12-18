# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Plan and verify the active Python environment from project requirements."""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from prodockit.installer_process import InstallerCleanupError, run_installer
from prodockit.pins import TESTED_VERSIONS
from prodockit.project_requirements import declarations, requirements_path
from prodockit.renderer_resilience import (
    DEFAULT_RETRY_DELAYS,
    RetryReporter,
    failure_with_history,
    run_with_retries,
)

TOOLCHAIN_MANIFEST = ".prodockit-toolchain.toml"
WHEELHOUSE_ENV = "PDK_WHEELHOUSE"
PYPI_MIRROR_ENV = "PDK_PYPI_MIRROR"
DOWNLOAD_CACHE_ENV = "PDK_NATIVE_DOWNLOAD_CACHE"

PYTHON_PACKAGES = (
    "zensical",
    "prodockit",
    "markdown",
    "pymdown-extensions",
)
DISPLAY_NAMES: Mapping[str, str] = {
    "zensical": "Zensical",
    "weasyprint": "WeasyPrint",
    "prodockit": "Prodockit",
    "markdown": "Markdown",
    "pymdown-extensions": "PyMdown Extensions",
    "python": "Python",
}


class ToolchainError(RuntimeError):
    """The supported toolchain could not be planned, installed or verified."""


@dataclass(frozen=True)
class ToolAction:
    package: str
    installed: str | None
    supported: str
    action: str

    @property
    def description(self) -> str:
        name = DISPLAY_NAMES.get(self.package, self.package)
        if self.action == "install":
            return f"install {self.supported}"
        if self.action == "repair":
            return f"repair {name} Python dependencies"
        return f"resolve {self.supported} from installed {self.installed}"


@dataclass(frozen=True)
class ToolchainPlan:
    actions: tuple[ToolAction, ...]
    declaration_changes: tuple[str, ...]
    commands: tuple[tuple[str, ...], ...]
    files: tuple[Path, ...]
    blocked: str = ""
    offline: bool = False

    @property
    def needs_work(self) -> bool:
        return bool(self.actions or self.declaration_changes)

    @property
    def detail(self) -> str:
        if self.blocked:
            return self.blocked
        changes = [action.description for action in self.actions]
        if self.declaration_changes:
            changes.append(
                "add missing project declarations in " + ", ".join(self.declaration_changes)
            )
        return (
            "; ".join(changes) if changes else "installed packages satisfy the project requirements"
        )


def installed_distribution_version(package: str) -> str | None:
    """Return a distribution version without importing the package itself."""

    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def _fresh_distribution_versions(packages: Sequence[str]) -> dict[str, str | None]:
    """Read metadata in a new interpreter after pip has changed it."""

    script = """\
import importlib.metadata
import json
import sys

versions = {}
for name in sys.argv[1:]:
    try:
        versions[name] = importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        versions[name] = None
print(json.dumps(versions))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, *packages],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise ToolchainError(f"could not verify installed package versions: {result.stderr}")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ToolchainError(
            "installed package version verification returned invalid data"
        ) from error
    return {package: value.get(package) for package in packages}


def installed_python_version() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def is_limited_test_python(version: str) -> bool:
    """Whether package compatibility is tested but Adopt alignment is not."""
    try:
        return Version("3.11") <= Version(version) < Version(TESTED_VERSIONS["python"])
    except InvalidVersion:
        return False


def _declarations(root: Path) -> tuple[Path, tuple[str, ...], tuple[Path, ...]]:
    requirements = requirements_path(root)
    names = {
        canonicalize_name(item.requirement.name)
        for item in declarations(requirements)
        if not item.constraint
    }
    missing = tuple(package for package in ("zensical", "prodockit") if package not in names)
    files: tuple[Path, ...] = (requirements,) if missing else ()
    if not (root / ".python-version").is_file():
        files += (root / ".python-version",)
    return requirements, missing, files


def pip_install_command(
    packages: Sequence[str],
    *,
    offline: bool = False,
    dependencies: bool = True,
) -> tuple[str, ...]:
    return pip_install_specifier_command(
        tuple(f"{package}=={TESTED_VERSIONS[package]}" for package in packages),
        offline=offline,
        dependencies=dependencies,
    )


def pip_install_specifier_command(
    specifiers: Sequence[str],
    *,
    offline: bool = False,
    dependencies: bool = True,
) -> tuple[str, ...]:
    """Build the resilient pip command for exact, caller-resolved specs.

    Adopt normally supplies names from :data:`TESTED_VERSIONS`. Template sync
    has one earlier prerequisite: it must install the exact Prodockit release
    paired with the incoming template before that release can plan Adopt. Keep
    both routes on the same interpreter, mirror, wheelhouse and retry policy.
    """
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--retries",
        "5",
        "--timeout",
        "30",
        "--prefer-binary",
        "--upgrade-strategy",
        "only-if-needed",
    ]
    if not dependencies:
        # These distributions are already installed, so their dependency set
        # has already been provisioned. Re-resolving it can make an otherwise
        # valid exact upgrade/downgrade impossible on platforms where an
        # optional transitive wheel is unavailable (notably Brotli on Windows
        # ARM64). Pip still installs the genuine requested distribution wheel.
        command.append("--no-deps")
    wheelhouse = os.environ.get(WHEELHOUSE_ENV, "").strip()
    mirror = os.environ.get(PYPI_MIRROR_ENV, "").strip()
    if offline:
        command.append("--no-index")
        if wheelhouse:
            command.extend(("--find-links", wheelhouse))
    elif mirror:
        # An explicitly configured institutional mirror is tried alongside
        # PyPI. Pip selects a compatible exact version from either source.
        command.extend(("--extra-index-url", mirror))
    command.extend(specifiers)
    return tuple(command)


def pip_install_requirements_command(
    requirements: Path | None,
    specifiers: Sequence[str] = (),
    *,
    offline: bool = False,
) -> tuple[str, ...]:
    """Build the shared resilient command for a requirements file plus extras."""

    command = list(pip_install_specifier_command((), offline=offline))
    if requirements is not None:
        command.extend(("-r", str(requirements)))
    command.extend(specifiers)
    return tuple(command)


def dependency_repairs(
    packages: Sequence[str],
    *,
    selected_extras: Mapping[str, frozenset[str]] | None = None,
    constraints: Mapping[str, Sequence[Requirement]] | None = None,
) -> tuple[str, ...]:
    """Check each installed runtime's dependency graph, excluding unused extras."""

    def broken(
        package: str, visited: set[tuple[str, frozenset[str]]], extras: frozenset[str] = frozenset()
    ) -> bool:
        name = canonicalize_name(package)
        key = (name, extras)
        if key in visited:
            return False
        visited.add(key)
        try:
            distribution = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            return True
        for value in distribution.requires or ():
            requirement = Requirement(value)
            if requirement.marker and not any(
                requirement.marker.evaluate({"extra": extra}) for extra in ("", *extras)
            ):
                continue
            try:
                version = importlib.metadata.version(requirement.name)
            except importlib.metadata.PackageNotFoundError:
                return True
            inherited = (constraints or {}).get(canonicalize_name(requirement.name), ())
            if (
                version not in requirement.specifier
                or any(not item.specifier.contains(version, prereleases=True) for item in inherited)
                or broken(requirement.name, visited, frozenset(requirement.extras))
            ):
                return True
        return False

    return tuple(
        package
        for package in packages
        if broken(package, set(), (selected_extras or {}).get(package, frozenset()))
    )


def requirement_actions(
    requirements: Path, *, missing: Sequence[str] = (), fresh: bool = False
) -> tuple[ToolAction, ...]:
    """Check declared dependencies against the active environment."""
    requirements_plan = tuple(
        item
        for item in declarations(requirements)
        if item.requirement.marker is None or item.requirement.marker.evaluate()
    )
    required: dict[str, list[Requirement]] = {
        package: [Requirement(package)] for package in missing
    }
    constraints: dict[str, list[Requirement]] = {}
    for item in requirements_plan:
        target = constraints if item.constraint else required
        target.setdefault(canonicalize_name(item.requirement.name), []).append(item.requirement)
    installed = (
        _fresh_distribution_versions(tuple(required))
        if fresh
        else {package: installed_distribution_version(package) for package in required}
    )
    actions = [
        ToolAction(package, version, str(requirement), "install" if version is None else "resolve")
        for package, items in required.items()
        for version in (installed[package],)
        for requirement in (*items, *constraints.get(package, ()))
        if version is None
        or (requirement.specifier and not requirement.specifier.contains(version, prereleases=True))
    ]
    if not actions:
        extras = {
            package: frozenset(extra for item in items for extra in item.extras)
            for package, items in required.items()
        }
        actions.extend(
            ToolAction(package, installed[package], package, "repair")
            for package in dependency_repairs(
                tuple(required), selected_extras=extras, constraints=constraints
            )
        )
    return tuple(actions)


def plan(root: Path, *, offline: bool = False, fresh: bool = False) -> ToolchainPlan:
    python = installed_python_version()
    supported_python = TESTED_VERSIONS["python"]
    requirements, missing, files = _declarations(root)
    declaration_changes = tuple(path.relative_to(root).as_posix() for path in files)
    if python != supported_python:
        if is_limited_test_python(python):
            reason = (
                f"Python {python} is supported for Prodockit package use with compatibility "
                f"tests, but full Adopt toolchain integration is qualified on Python "
                f"{supported_python}. No packages or project files will be changed. "
                f"Create and activate a Python {supported_python} virtual environment "
                "before running `prodockit adopt`."
            )
        else:
            reason = (
                f"Python {python} is active, but this Prodockit release supports its tested "
                f"Python {supported_python} toolchain. No packages or project files will be "
                f"changed. Run `prodockit bootstrap` or create and activate a Python "
                f"{supported_python} virtual environment, then rerun `prodockit adopt`."
            )
        return ToolchainPlan(
            (),
            declaration_changes,
            (),
            files,
            blocked=reason,
            offline=offline,
        )

    actions = requirement_actions(requirements, missing=missing, fresh=fresh)
    commands = (
        (
            pip_install_requirements_command(
                requirements if requirements.is_file() else None, missing, offline=offline
            ),
        )
        if actions
        else ()
    )
    return ToolchainPlan(tuple(actions), declaration_changes, commands, files, offline=offline)


def write_declarations(root: Path) -> list[Path]:
    """Add missing core dependencies without altering project requirements."""

    from prodockit.config_integrity import check_project

    check_project(root, ToolchainError)
    requirements, missing, files = _declarations(root)
    if missing:
        source = requirements.read_bytes() if requirements.is_file() else b""
        newline = b"\r\n" if b"\r\n" in source else b"\n"
        separator = newline if source and not source.endswith(b"\n") else b""
        requirements.parent.mkdir(parents=True, exist_ok=True)
        requirements.write_bytes(
            source + separator + newline.join(p.encode() for p in missing) + newline
        )
    python_file = root / ".python-version"
    if python_file in files:
        python_file.write_text(TESTED_VERSIONS["python"] + "\n", encoding="utf-8")
    return list(files)


def _command_detail(result: subprocess.CompletedProcess[str]) -> str:
    return "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())


def _run_resilient(
    command: Sequence[str],
    *,
    root: Path,
    reporter: RetryReporter | None,
    offline: bool,
) -> None:
    def invoke() -> subprocess.CompletedProcess[str]:
        try:
            return run_installer(
                list(command),
                cwd=root,
                timeout=1800,
            )
        except InstallerCleanupError as error:
            raise ToolchainError(str(error)) from error

    result = run_with_retries(
        "toolchain installation",
        invoke,
        succeeded=lambda completed: completed.returncode == 0,
        failure_detail=_command_detail,
        retry_delays=() if offline else DEFAULT_RETRY_DELAYS,
        reporter=reporter,
    )
    if result.value.returncode:
        detail = failure_with_history(
            _command_detail(result.value), result.attempts, result.transient_failures
        )
        raise ToolchainError(f"toolchain command failed: {' '.join(command)}\n{detail}")


def run_install_command(
    command: Sequence[str],
    *,
    root: Path,
    reporter: RetryReporter | None = None,
    offline: bool = False,
) -> None:
    """Run one planned installer through the shared bounded retry path."""

    _run_resilient(command, root=root, reporter=reporter, offline=offline)


def apply(
    root: Path,
    *,
    offline: bool = False,
    reporter: RetryReporter | None = None,
) -> list[Path]:
    """Apply and verify a complete plan; declarations are committed last."""

    from prodockit.config_integrity import check_project

    check_project(root, ToolchainError)
    planned = plan(root, offline=offline)
    if planned.blocked:
        raise ToolchainError(planned.blocked)
    for command in planned.commands:
        _run_resilient(command, root=root, reporter=reporter, offline=offline)
        importlib.invalidate_caches()

    # Verify installed state before changing the project's declarations. A
    # failed package/download step therefore cannot claim the project uses a
    # combination that was never actually reached.
    remaining = tuple(action for action in plan(root, offline=offline, fresh=True).actions)
    if remaining:
        raise ToolchainError(
            "installation finished but version verification failed: "
            + "; ".join(action.description for action in remaining)
        )
    written = write_declarations(root)
    verified = plan(root, offline=offline, fresh=True)
    if verified.blocked or verified.needs_work:
        raise ToolchainError(f"project requirements verification is incomplete: {verified.detail}")
    return written


def _cache_root() -> Path:
    configured = os.environ.get(DOWNLOAD_CACHE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    platform_name: str = sys.platform
    if platform_name == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "prodockit" / "Cache" / "downloads"
    if platform_name == "darwin":
        return Path.home() / "Library" / "Caches" / "prodockit" / "downloads"
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "prodockit" / "downloads"
