# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Check that the active build environment satisfies a project's floors.

``prodockit pins --check`` compares declarations committed to the project.
This module deliberately does something different: it compares the tools
which are about to run with the requirements beside the selected project
configuration. Keeping the two checks separate makes pins deterministic in
CI while preventing a local PDF build from silently using an older venv.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from prodockit import __version__
from prodockit._zensical import _installed_zensical_version
from prodockit.project_requirements import declarations, requirements_path


class BuildEnvironmentError(RuntimeError):
    """The active Python environment cannot satisfy the project build."""


def project_environment_activation_command() -> str:
    """The project-local activation command for the current platform."""

    if os.name == "nt":
        return r".\.venv\Scripts\Activate.ps1"
    return "source .venv/bin/activate"


def project_environment_problem(root: str | Path) -> str | None:
    """Describe a mismatch; each command decides whether it is blocking."""
    from prodockit.diagnostics import same_path

    expected = Path(root).expanduser().resolve() / ".venv"
    if expected.is_dir() and not same_path(sys.prefix, str(expected)):
        activation = project_environment_activation_command()
        return (
            f"Active Python is not the project's .venv: running {sys.prefix}; "
            f"project environment {expected}. Run `{activation}`, then rerun the command."
        )
    return None


@dataclass(frozen=True)
class RequirementFloor:
    package: str
    version: str
    path: Path


def requirement_floors(config_file: str | Path) -> list[RequirementFloor]:
    """Read compatibility floors beside the selected project configuration."""
    path = requirements_path(Path(config_file).expanduser().resolve().parent)
    return [
        RequirementFloor(item.requirement.name.lower(), specifier.version, item.path)
        for item in declarations(path)
        if item.requirement.name.lower() in {"zensical", "prodockit"}
        and (item.requirement.marker is None or item.requirement.marker.evaluate())
        for specifier in item.requirement.specifier
        if specifier.operator == ">="
    ]


def check_pdf_environment(config_file: str | Path) -> None:
    """Stop before building if active tools violate project constraints."""
    requirements = requirements_path(Path(config_file).expanduser().resolve().parent)
    inputs = [
        item
        for item in declarations(requirements)
        if item.requirement.name.lower() in {"zensical", "prodockit"}
        and (item.requirement.marker is None or item.requirement.marker.evaluate())
        and item.requirement.specifier
    ]
    if not inputs:
        return
    installed = {"prodockit": __version__, "zensical": _installed_zensical_version()}
    failures = [
        f"{item.requirement.name.lower()} {active} is active, but "
        f"{item.path.name} requires {item.requirement}"
        for item in inputs
        for active in (installed[item.requirement.name.lower()],)
        if active == "unknown" or not item.requirement.specifier.contains(active, prereleases=True)
    ]
    if not failures:
        return
    python = Path(sys.executable)
    raise BuildEnvironmentError(
        f"{'; '.join(failures)}. Active Python: {python}. Activate this project's virtual "
        f"environment and run `{python} -m pip install -r {requirements}`, then "
        "run `prodockit pdf` again."
    )
