# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Captured bytes and their isolated paths for portable preparation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from prodockit.branding import Branding
from prodockit.portable import PortableError
from prodockit.project_config import ProjectConfig

SNIPPETS_DIRECTORY = ".inputs/snippets"
EMOJI_EXTENSION = "pymdownx.emoji"
SnapshotIdentity = tuple[dict[str, str], str | None, str | None, str | None]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class MaterializedInputs:
    docs_dir: Path
    paths: Mapping[Path, Path]
    theme_dir: Path | None
    icon_dirs: tuple[Path, ...]

    def dependency(self, original: Path) -> Path:
        try:
            return self.paths[original.resolve()]
        except KeyError as error:
            raise PortableError(f"dependency was not captured: {original}") from error


@dataclass(frozen=True)
class InputSnapshot:
    config: ProjectConfig
    files: Mapping[Path, bytes]
    theme_dir: Path | None = None
    snippets: frozenset[Path] = frozenset()
    macro_module: Path | None = None
    git_short_tag: str | None = None
    branding: Branding | None = None
    icon_dirs: tuple[Path, ...] = ()
    cover: dict[str, str] | None = None
    uses_bibliography: bool = False

    @property
    def hashes(self) -> dict[str, str]:
        return {str(path): digest(data) for path, data in sorted(self.files.items())}

    @property
    def branding_hash(self) -> str | None:
        if self.branding is None:
            return None
        contents = json.dumps((self.branding.variables, self.branding.assets), sort_keys=True)
        return digest(contents.encode("utf-8"))

    @property
    def cover_hash(self) -> str | None:
        if self.cover is None:
            return None
        return digest(json.dumps(self.cover, sort_keys=True).encode("utf-8"))

    @property
    def identity(self) -> SnapshotIdentity:
        return self.hashes, self.git_short_tag, self.branding_hash, self.cover_hash

    @property
    def documents(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.config.docs_dir).as_posix(): data
            for path, data in sorted(self.files.items())
            if path.is_relative_to(self.config.docs_dir)
        }

    @property
    def sources(self) -> dict[str, str]:
        return {
            name: data.decode("utf-8")
            for name, data in self.documents.items()
            if Path(name).suffix.lower() == ".md"
        }

    def materialize(self, root: Path) -> MaterializedInputs:
        """Write the captured bytes, never reopening author-owned inputs."""
        paths: dict[Path, Path] = {}
        theme = None
        if self.theme_dir is not None:
            theme = Path(".inputs/theme")
            if self.theme_dir.is_relative_to(self.config.docs_dir):
                theme = Path(".inputs/docs") / self.theme_dir.relative_to(self.config.docs_dir)
            (root / theme).mkdir(parents=True, exist_ok=True)
        icon_dirs = tuple(Path(f".inputs/icons/{index}") for index, _ in enumerate(self.icon_dirs))
        for directory in icon_dirs:
            (root / directory).mkdir(parents=True, exist_ok=True)
        for index, (original, data) in enumerate(sorted(self.files.items())):
            snippet = (
                Path(SNIPPETS_DIRECTORY) / original.relative_to(self.config.root)
                if original in self.snippets else None
            )
            icons = [
                target / original.relative_to(source)
                for source, target in zip(self.icon_dirs, icon_dirs, strict=True)
                if original.suffix.lower() == ".svg" and original.is_relative_to(source)
            ]
            if original == self.config.path:
                relative = Path(".inputs/config.toml")
            elif original.is_relative_to(self.config.docs_dir):
                relative = Path(".inputs/docs") / original.relative_to(self.config.docs_dir)
            elif theme is not None and self.theme_dir is not None and original.is_relative_to(
                self.theme_dir
            ):
                relative = theme / original.relative_to(self.theme_dir)
            elif snippet is not None:
                relative = snippet
            elif icons:
                relative = icons[0]
            else:
                relative = Path(".inputs/dependencies") / str(index) / original.name
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            paths[original] = target
            copies = icons + ([snippet] if snippet is not None else [])
            for extra in copies:
                if extra == relative:
                    continue
                copy = root / extra
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(data)
        # Empty documentation directories still have a well-defined capture.
        docs = root / ".inputs/docs"
        docs.mkdir(parents=True, exist_ok=True)
        return MaterializedInputs(docs, paths, theme, icon_dirs)
