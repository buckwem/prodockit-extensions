# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Deny Prodockit access to current-page context in the CLI and its children."""

import sys
from importlib import import_module

from prodockit import _zensical_page_context
from prodockit.headings import HeadingsTreeprocessor


def _forbidden(*args, **kwargs):
    raise AssertionError("portable rendering called the legacy Zensical page-context API")


_zensical_page_context._rendering_context = _forbidden
HeadingsTreeprocessor.run = _forbidden

try:
    _context = import_module("zensical.extensions.context")
except ModuleNotFoundError as error:
    if error.name != "zensical.extensions.context":
        raise
else:
    _preprocessor = getattr(_context, "ContextPreprocessor", None)
    _original = getattr(_preprocessor, "from_markdown", None)
    if _original is not None:
        def _from_markdown(cls, md):
            caller = sys._getframe(1).f_globals.get("__name__", "")
            if caller == "prodockit" or caller.startswith("prodockit."):
                _forbidden()
            return _original(md)

        # Zensical's native extensions may still use their own renderer state.
        _preprocessor.from_markdown = classmethod(_from_markdown)

PRIVATE_CONTEXT_DISABLED = True
