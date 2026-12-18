# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Read project dependency declarations for checks and planning.

Pip remains responsible for resolving and installing the original file, including
options and requirement syntax that the local checks do not interpret.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from packaging.requirements import InvalidRequirement, Requirement

PATHS = (Path("requirements.txt"), Path("requirements/docs.txt"), Path("docs/requirements.txt"))

_INCLUDE = re.compile(
    r"^(?P<flag>--requirement|--constraint|-r|-c)(?:\s+|=|(?<=-r)|(?<=-c))(?P<file>.+)$"
)
_COMMENT = re.compile(r"(?:^|\s+)#.*$")
_HASH = re.compile(r"\s+--hash(?:=|\s).*$")


@dataclass(frozen=True)
class Declaration:
    requirement: Requirement
    path: Path
    constraint: bool


def requirements_path(root: Path) -> Path:
    return next((root / path for path in PATHS if (root / path).is_file()), root / PATHS[0])


def declarations(path: Path) -> Iterator[Declaration]:
    """Read named declarations from a file and its local includes."""

    def scan(file: Path, constraint: bool) -> Iterator[Declaration]:
        key = (file.resolve(), constraint)
        if key in seen or not file.is_file():
            return
        seen.add(key)
        content = file.read_text(encoding="utf-8").replace("\\\n", "")
        for raw in content.splitlines():
            line = _COMMENT.sub("", raw).strip()
            if match := _INCLUDE.fullmatch(line):
                relative = match["file"].strip().strip("'" + '"')
                if Path(relative).is_absolute() or not urlsplit(relative).scheme:
                    yield from scan(
                        file.parent / relative,
                        constraint or match["flag"] in {"-c", "--constraint"},
                    )
                continue
            try:
                requirement = Requirement(_HASH.sub("", line))
            except InvalidRequirement:
                continue
            yield Declaration(requirement, file, constraint)

    seen: set[tuple[Path, bool]] = set()
    yield from scan(path, False)
