# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Keep private Zensical access behind the remaining legacy adapters."""

from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "prodockit"

# Prodockit deliberately uses Zensical's documented CLI rather than its Python
# package, including for version lookup.  A normal extension name in a config
# string is not an API dependency and is therefore outside this AST scan; a
# string literal passed to ``importlib.import_module`` is an import and is
# inventoried below.
PAGE_CONTEXT_ADAPTER = "prodockit._zensical_page_context"

# Transitional inventory.  Every removal must shrink this mapping in the same
# change; every addition fails the test and requires an explicit design review.
EXPECTED_PRODUCTION_IMPORTS = {
    "_zensical_page_context.py": {"zensical.extensions.context"},
}
LEGACY_PAGE_CONTEXT_CONSUMERS = {"_zensical.py", "image_hotspots.py"}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = ".".join(("prodockit", *path.relative_to(SOURCE).parent.parts))
    direct_import_module_names = {"__import__"} | {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "importlib"
        for alias in node.names
        if alias.name == "import_module"
    }
    importlib_module_names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "importlib"
    }
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            names = (module, *(f"{module}.{alias.name}" for alias in node.names))
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and (
                (isinstance(node.func, ast.Name) and node.func.id in direct_import_module_names)
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in importlib_module_names
                )
            )
        ):
            name = node.args[0].value
            names = (resolve_name(name, package) if name.startswith(".") else name,)
        else:
            continue
        found.update(names)
    return found


def test_undocumented_zensical_production_imports_match_the_shrinking_inventory() -> None:
    actual = {
        path.relative_to(SOURCE).as_posix(): imports
        for path in SOURCE.rglob("*.py")
        if (
            imports := {
                name for name in _imported_modules(path)
                if name == "zensical" or name.startswith("zensical.")
            }
        )
    }

    assert actual == EXPECTED_PRODUCTION_IMPORTS, (
        "Undocumented Zensical imports changed. Issue #561 requires this "
        "inventory to shrink as legacy integrations are retired; "
        "do not add a new internal dependency to make another change work."
    )


def test_page_context_adapter_is_only_imported_by_legacy_rendering() -> None:
    actual = {
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if PAGE_CONTEXT_ADAPTER in _imported_modules(path)
    }
    assert actual == LEGACY_PAGE_CONTEXT_CONSUMERS, (
        "Only the existing legacy consumers may import the private page-context adapter. "
        "Remove a consumer from the inventory when its dependency is retired."
    )
