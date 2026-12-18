# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Resolve declared website branding for native macros and portable preparation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

SETTINGS = "pdk_branding"
_RESERVED = {
    "applied_release", "config", "context", "environment", "extra", "files",
    "filters", "git", "macros", "navigation", "now", "page", "plugin",
    "acronym_style", "glossary_style", "heading_counter_reset", "reference_style",
    "repo_url", "word_count",
}


@dataclass(frozen=True)
class Branding:
    variables: dict[str, str | int | bool]
    assets: dict[str, str]

    def __post_init__(self) -> None:
        if self.assets.keys() & set(self.assets.values()):
            raise ValueError("branding asset sources and destinations must be distinct")


def _profile(data: Any, location: str) -> Branding:
    if not isinstance(data, dict) or data.keys() - {"variables", "assets"}:
        raise ValueError(f"{location}: expected variables and assets tables")
    variables = data.get("variables", {})
    if not isinstance(variables, dict) or any(
        not name.isidentifier() or name.startswith(("pdk_", "_")) or name in _RESERVED
        or not isinstance(value, (str, int, bool))
        for name, value in variables.items()
    ):
        raise ValueError(f"{location}: expected custom names and string, integer or bool values")
    assets = data.get("assets", {})
    if not isinstance(assets, dict):
        raise ValueError(f"{location}: expected an assets table")
    for dest, source in assets.items():
        for value in (dest, source):
            if not isinstance(value, str):
                raise ValueError(f"{location}: asset paths must be strings")
            path = PurePosixPath(value)
            if (
                not path.parts or path.is_absolute() or path.as_posix() != value
                or any(part.startswith(".") or ":" in part or "\\" in part for part in path.parts)
                or path.suffix.lower() in {".md", ".markdown", ".mdown", ".mkd"}
            ):
                raise ValueError(f"{location}: use documentation-relative asset paths: {value!r}")
    return Branding(variables, assets)


def resolve_branding(project: dict[str, Any], repo_url: str) -> Branding | None:
    extra = project.get("extra") or {}
    if SETTINGS not in extra:
        return None
    settings = extra[SETTINGS]
    location = f"project.extra.{SETTINGS}"
    if not isinstance(settings, dict) or settings.keys() - {"default", "hosts"}:
        raise ValueError(f"{location}: expected default and hosts tables")
    default = _profile(settings.get("default", {}), f"{location}.default")
    hosts = settings.get("hosts", {})
    if not isinstance(hosts, dict):
        raise ValueError(f"{location}.hosts: expected a hostname-to-profile table")
    profiles = {}
    for name, data in hosts.items():
        if name != name.lower() or not all(
            label and label.replace("-", "").isalnum() for label in name.split(".")
        ):
            raise ValueError(f"{location}.hosts: invalid hostname {name!r}")
        profiles[name] = _profile(data, f"{location}.hosts.{name}")

    for host in (
        os.environ.get("CI_SERVER_HOST", ""),
        *(urlsplit(url or "").hostname or ""
          for url in (repo_url, project.get("repo_url"), project.get("site_url"))),
    ):
        host = host.strip().lower().rstrip(".")
        match = max(
            (name for name in profiles if host == name or host.endswith("." + name)),
            key=len,
            default=None,
        )
        if match is not None:
            profile = profiles[match]
            return Branding(default.variables | profile.variables, default.assets | profile.assets)
    return default


def apply_branding_assets(docs_dir: Path, branding: Branding) -> None:
    """Write the selected assets before the native renderer inventories the site."""
    from prodockit.template_sync import atomic_write

    root = docs_dir.resolve()
    replacements = {}
    for destination, source in branding.assets.items():
        source_path = root / source
        target_path = root / destination
        if source_path.resolve() != source_path or target_path.resolve() != target_path:
            raise ValueError("branding assets require paths without symlinks")
        replacements[target_path] = source_path.read_bytes()
    for path, contents in replacements.items():
        if not path.is_file() or path.read_bytes() != contents:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, contents)
