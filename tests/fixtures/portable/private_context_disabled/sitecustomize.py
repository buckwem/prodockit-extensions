# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Deny Prodockit access to current-page context in the CLI and its children."""

import sys
from importlib import import_module
from importlib.util import find_spec


def _forbidden(*args, **kwargs):
    raise AssertionError("portable rendering called the legacy Zensical page-context API")


def _disable_private_context():
    from prodockit import _zensical_page_context
    from prodockit.headings import HeadingsTreeprocessor

    _zensical_page_context._rendering_context = _forbidden
    HeadingsTreeprocessor.run = _forbidden

    try:
        context = import_module("zensical.extensions.context")
    except ModuleNotFoundError as error:
        if error.name != "zensical.extensions.context":
            raise
    else:
        preprocessor = getattr(context, "ContextPreprocessor", None)
        original = getattr(preprocessor, "from_markdown", None)
        if original is None:
            return

        def from_markdown(cls, md):
            caller = sys._getframe(1).f_globals.get("__name__", "")
            if caller == "prodockit" or caller.startswith("prodockit."):
                _forbidden()
            return original(md)

        # Zensical's native extensions may still use their own renderer state.
        preprocessor.from_markdown = classmethod(from_markdown)


# The inherited PYTHONPATH can also reach separate PDF runtime interpreters.
if find_spec("prodockit") is not None:
    _disable_private_context()
    PRIVATE_CONTEXT_DISABLED = True
