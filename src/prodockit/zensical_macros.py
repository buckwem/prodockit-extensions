# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Generic Jinja macros/variables for a Zensical project's own `macros.py`
(via Zensical's `zensical.extensions.macros` plugin) - the pieces a
professional/academic report commonly wants that aren't specific to any one
project: a site-wide word count, the git-detected repository URL, the
successfully applied template release, chapter/appendix numbering that continues across pages,
and reference/acronym/glossary list spacing that matches `prodockit.pdf`'s
own PDF output.

Add it alongside your own project's `macros.py` (which keeps anything
genuinely project-specific - institution branding, a custom macro, and so
on) via `zensical.toml`:

```toml
[project.markdown_extensions.zensical.extensions.macros]
module_name = "macros"
modules = ["prodockit.zensical_macros"]
```

Zensical's macros plugin loads `module_name` and every entry in `modules`,
merging all of their `define_env()` contributions into the same Jinja
environment - so a project with no macros of its own can just use
`modules = ["prodockit.zensical_macros"]` alone, dropping `module_name`/
`macros.py` entirely.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import warnings
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urlparse, urlunparse

from prodockit.branding import resolve_branding
from prodockit.headings import prescan
from prodockit.project_config import find_project_config, load_project_config
from prodockit.settings import flatten_nav, reference_style_values, validate_extra_settings
from prodockit.template_sync import STAMP_FILE, read_applied_release
from prodockit.tools import find
from prodockit.wordcount import compute_word_count

# Front matter flag excluding a page from the site-wide word count - see
# "Word count" in a project's own customisation docs. Shared with
# prodockit.pdf's own PDF-side word count, if a project computes one there too.
WORD_COUNT_EXCLUDED_FRONT_MATTER_KEY = "exclude_from_word_count"
_LEGACY_MACRO_CALL = re.compile(
    r"\{\{\s*(heading_counter_reset|reference_style|acronym_style|glossary_style)\s*\("
)
_warned_legacy_macros: set[str] = set()


def find_legacy_macro_calls(
    docs_dir: pathlib.Path, include_dirs: Iterable[pathlib.Path] = ()
) -> list[tuple[pathlib.Path, str]]:
    """Find live legacy Jinja calls in Markdown and configured include directories."""
    found: list[tuple[pathlib.Path, str]] = []
    paths = {path for root in (docs_dir, *include_dirs) if root.is_dir() for path in root.rglob("*.md")}
    for path in sorted(paths):
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        source = re.sub(r"\{%\s*raw\s*%\}.*?\{%\s*endraw\s*%\}", "", source, flags=re.S)
        source = re.sub(r"(?m)^\s*(```|~~~).*?^\s*\1[^\n]*$", "", source, flags=re.S | re.M)
        found.extend((path, match.group(1)) for match in _LEGACY_MACRO_CALL.finditer(source))
    return found


def _front_matter_flag(text: str, key: str) -> bool:
    """True if the Markdown source sets `key: true` in its YAML front matter."""
    if not text.startswith("---"):
        return False
    parts = text.split("---", 2)
    if len(parts) < 3:
        return False
    return bool(
        re.search(rf"^{re.escape(key)}:\s*true\s*$", parts[1], re.MULTILINE | re.IGNORECASE)
    )


def _compute_site_word_count(
    config: dict[str, Any], *, sources: Mapping[str, str] | None = None,
) -> str:
    """Sums the prose word count across every nav page except the first
    (assumed to be the cover page) and any page flagged
    `exclude_from_word_count: true`. Returns a comma-formatted string (e.g.
    `"9,971"`) ready to drop straight into a page with `{{ pdk_word_count }}`."""
    docs_dir = config.get("docs_dir") or "docs"
    nav_pages = flatten_nav(config.get("nav") or [])
    counted_texts = []
    for nav_page in nav_pages[1:]:
        url = nav_page["url"]
        if sources is None:
            try:
                with open(os.path.join(docs_dir, url), encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                continue
        else:
            text = sources.get(pathlib.PurePath(url).as_posix(), "")
        if not _front_matter_flag(text, WORD_COUNT_EXCLUDED_FRONT_MATTER_KEY):
            counted_texts.append(text)
    return f"{compute_word_count(counted_texts):,}"


def _get_repo_url(*, cwd: pathlib.Path | None = None) -> str:
    """Returns the fully-qualified https:// URL for the repo's origin
    remote (converting from `git@host:path.git` SSH syntax if necessary).
    Returns `""` if there's no git remote configured (e.g. the project
    hasn't been cloned/initialised yet).

    Deliberately computed from the local git remote rather than
    `project.repo_url` in `zensical.toml`: it's meant to reflect wherever
    *this* checkout actually points (e.g. a CI job's own token-embedded
    remote, stripped below), which in practice usually - but isn't
    guaranteed to - match the configured value."""
    try:
        remote_url = (
            subprocess.check_output(
                [find("git"), "config", "--get", "remote.origin.url"],
                stderr=subprocess.DEVNULL,
                cwd=cwd,
            )
            .decode("utf-8")
            .strip()
        )
    except Exception:
        return ""
    if not remote_url:
        return ""
    ssh_match = re.match(r"^git@([^:]+):(.+?)(?:\.git)?$", remote_url)
    if ssh_match:
        host, path = ssh_match.group(1), ssh_match.group(2)
        return f"https://{host}/{path}"
    if remote_url.lower().startswith(("http://", "https://")):
        remote_url = re.sub(r"\.git$", "", remote_url)
        parsed = urlparse(remote_url)
        if parsed.username or parsed.password:
            netloc = parsed.hostname or ""
            if parsed.port:
                netloc += f":{parsed.port}"
            parsed = parsed._replace(netloc=netloc)
            remote_url = urlunparse(parsed)
        return remote_url
    return remote_url


def _get_release(*, cwd: pathlib.Path | None = None) -> str:
    """Returns the latest git tag reachable from HEAD (e.g. `"1.2.0"`), or
    `""` if this checkout has no tags at all - same defensive shell-out
    pattern as `_get_repo_url()` above.

    Deliberately a local git tag lookup (`git describe --tags --abbrev=0`)
    rather than a call to the GitHub/GitLab REST API for the latest
    *published* release: no host API token/rate limit to worry about, and
    it resolves identically for the website and for `prodockit pdf`, since
    both render through this same macro environment - unlike
    `prodockit.pdf`'s own `{RELEASE}` cover-page marker (see
    [Cover page markers](pdf.md#cover-page-markers)), which is PDF-only and
    does query the host API, for a project whose cover page isn't part of
    a live, macro-rendered site at all."""
    try:
        return (
            subprocess.check_output(
                [find("git"), "describe", "--tags", "--abbrev=0"],
                stderr=subprocess.DEVNULL,
                cwd=cwd,
            )
            .decode("utf-8")
            .strip()
        )
    except Exception:
        return ""


def _get_applied_release(project_root: pathlib.Path, initial_release: str = "") -> str:
    """Return the last template release successfully applied.

    A pristine template can initialise the value from Zensical's
    ``git.short_tag``. Once a stamp exists, only its explicit
    ``applied_release`` field is trusted: falling back to the current
    repository tag in an older student project would conflate the student's
    own release with the template release being audited.
    """
    release = read_applied_release(project_root)
    if release:
        return release
    if not (project_root / STAMP_FILE).exists():
        return initial_release
    return ""


def _short_tag(variables: Mapping[str, Any]) -> str:
    """Read Zensical's built-in ``git.short_tag`` without private APIs."""
    git = variables.get("git")
    value = git.get("short_tag") if isinstance(git, Mapping) else getattr(git, "short_tag", None)
    return value.strip() if isinstance(value, str) else ""


#: Set once a shallow-clone warning has been printed, so a `zensical serve`
#: session that rebuilds on every save doesn't repeat it endlessly.
_warned_about_shallow_clone = False


def _repository_is_shallow() -> bool:
    """True if this checkout is a shallow clone, which fetches no tags."""
    try:
        return (
            subprocess.check_output(
                [find("git"), "rev-parse", "--is-shallow-repository"],
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-8")
            .strip()
            == "true"
        )
    except Exception:
        return False


def _warn_if_release_lost_to_a_shallow_clone(release: str) -> bool:
    """Warns when ``git.short_tag`` is empty because the checkout is
    shallow, and returns whether it warned.

    A project with no tags at all is a perfectly normal state and is not
    worth a warning. A shallow clone is different: it fetches no tags even
    when the repository has them, so ``{{ git.short_tag }}`` resolves to
    an empty string and the cover line simply disappears - correct-looking
    output, no error, and it works in every full local clone. That combination
    has caused this exact bug twice (see prodockit-extensions#122).

    Warned once per process rather than per build, since `zensical serve`
    re-enters this on every save.
    """
    global _warned_about_shallow_clone
    if release or _warned_about_shallow_clone or not _repository_is_shallow():
        return False
    _warned_about_shallow_clone = True
    print(
        "⚠️  `git.short_tag` is empty because this is a shallow clone, which fetches "
        "no git tags - any `{{ git.short_tag }}` line will silently disappear. Use "
        '`fetch-depth: 0` (GitHub Actions) or `GIT_DEPTH: "0"` (GitLab CI).'
    )
    return True


def heading_counter_style(
    start_count: int = 0, letter: str | None = None, *, enabled: bool = True
) -> str:
    """Render the website numbering rules from an explicit page count."""
    if not enabled:
        return (
            "<style>\n"
            "  .md-typeset h1::before,\n"
            "  .md-typeset h2::before,\n"
            "  .md-typeset h3::before,\n"
            "  .md-nav--secondary > .md-nav__list > .md-nav__item > .md-nav__link .md-ellipsis::before,\n"
            "  .md-nav--secondary > .md-nav__list > .md-nav__item .md-nav__list > .md-nav__item > .md-nav__link .md-ellipsis::before {\n"
            '    content: "" !important;\n'
            "  }\n"
            '  .prodockit-figure-caption .caption-prefix::before { content: "Figure " !important; }\n'
            '  .prodockit-table-caption .caption-prefix::before { content: "Table " !important; }\n'
            "</style>"
        )
    if letter:
        return (
            "<style>\n"
            f'  .md-typeset h1::before {{ content: "Appendix {letter}. " !important; }}\n'
            f'  .md-typeset h2::before {{ content: "{letter}." counter(h2-count) " " !important; }}\n'
            f'  .md-typeset h3::before {{ content: "{letter}." counter(h2-count) "." counter(h3-count) " " !important; }}\n'
            f'  .md-nav--secondary > .md-nav__list > .md-nav__item > .md-nav__link .md-ellipsis::before {{ content: "{letter}." counter(toc2) " " !important; }}\n'
            f'  .md-nav--secondary > .md-nav__list > .md-nav__item .md-nav__list > .md-nav__item > .md-nav__link .md-ellipsis::before {{ content: "{letter}." counter(toc2) "." counter(toc3) " " !important; }}\n'
            f'  .prodockit-figure-caption .caption-prefix::before {{ content: "Figure {letter}." !important; }}\n'
            f'  .prodockit-table-caption .caption-prefix::before {{ content: "Table {letter}." !important; }}\n'
            "</style>"
        )
    return (
        "<style>\n"
        f"  .md-typeset {{ counter-reset: h1-count {start_count} !important; }}\n"
        "  .md-nav--primary,\n"
        "  .md-nav--secondary {\n"
        f"    counter-reset: toc1 {start_count + 1} !important;\n"
        "  }\n"
        "</style>"
    )


def define_env(env: Any, *, captured_cover: Mapping[str, str] | None = None) -> None:
    """Registers this module's variables/macros on `env` - see the module
    docstring for how to wire this into `zensical.toml`."""
    # ``variables`` is the macros plugin's documented public surface, but it
    # does not contain Zensical's resolved project configuration.  Read the
    # source file with Prodockit's own narrow model instead of reaching into
    # the plugin's private ``env.conf`` attribute.  The optional mapping is a
    # useful explicit injection point for embedding and unit tests; normal
    # Zensical builds take the file-backed branch.
    variables = getattr(env, "variables", {})
    config_value = variables.get("config")
    project_root = pathlib.Path.cwd()
    if isinstance(config_value, Mapping):
        config = dict(config_value)
    else:
        config_path = find_project_config()
        if config_path is None:
            raise RuntimeError(
                "prodockit macros could not find zensical.toml, zensical.yml, "
                "zensical.yaml, mkdocs.yml or mkdocs.yaml"
            )
        config = load_project_config(config_path).as_resolved_mapping()
        project_root = config_path.parent

    validate_extra_settings(
        config.get("extra"), groups=frozenset({"Shared rendering", "Website"})
    )
    short_tag = _short_tag(variables)
    _warn_if_release_lost_to_a_shallow_clone(short_tag or _get_release())
    if captured_cover is None:
        captured_cover = {
            "pdk_word_count": _compute_site_word_count(config),
            "pdk_repo_url": _get_repo_url(),
            "pdk_applied_release": _get_applied_release(project_root, short_tag),
        }
    env.variables.update(captured_cover)
    # Retain old variable names until the Template and User Guide migrations land.
    for name in ("word_count", "repo_url", "applied_release"):
        env.variables[name] = env.variables[f"pdk_{name}"]

    branding = resolve_branding(config, env.variables["pdk_repo_url"])
    if branding is not None:
        env.variables.update(branding.variables)

    @env.macro  # type: ignore[untyped-decorator]
    def pdk_festive() -> str:
        """Emit the opt-in festive configuration for the managed website script."""
        import html
        import json

        settings = (config.get("extra") or {}).get("festive") or {}
        if not isinstance(settings, dict):
            raise ValueError("extra.festive must be a configuration table")
        if settings.get("enabled") is not True:
            return ""
        payload = html.escape(json.dumps(settings), quote=True)
        return f'<span hidden data-pdk-festive="{payload}"></span>'

    @env.macro  # type: ignore[untyped-decorator]
    def pdk_heading_counter_reset(page: Any) -> str:
        """Continues chapter/section numbering (and the matching sidebar
        numbering) across pages, from this page's position in nav - see
        `prodockit.headings.prescan()`, the single source of truth for what
        number/letter a page actually gets, so this always matches what
        `\\ref{}` shows for a heading on this page. Usage: place
        `{{ pdk_heading_counter_reset(page) }}` near the top of each page;
        nothing else needs to change when pages are reordered or headings
        are added/removed.

        A page flagged `is_appendix: true` in its own front matter gets
        letter-based numbering instead - "Appendix A", "A.1", "A.1.1" -
        matching `prodockit.headings`' own `appendix_attr` default.
        """
        extra = config.get("extra") or {}
        if not bool(extra.get("heading_numbering", True)):
            return heading_counter_style(enabled=False)
        page_path = getattr(page, "path", "")
        result = prescan()
        start_counts, appendix_letters = result if result is not None else ({}, {})
        return heading_counter_style(start_counts.get(page_path, 0), appendix_letters.get(page_path))

    @env.macro  # type: ignore[untyped-decorator]
    def pdk_reference_style() -> str:
        """Controls the layout of `.reference` paragraphs on a references
        page. The default look is the "european" style: single line
        spacing throughout, no indent, entries close together - spacing
        set by `project.extra.reference_spacing_european`. Set
        `project.extra.reference_style = "global"` in `zensical.toml` to
        switch to the common APA/MLA/Chicago style instead - single line
        spacing within each entry, but double spacing *between* entries
        (`reference_spacing_global`), with a hanging indent on wrapped
        lines (`reference_indent_global`). Usage: place
        `{{ pdk_reference_style() }}` once near the top of the references
        page."""
        extra = config.get("extra") or {}
        style, spacing_european, indent_global, spacing_global = reference_style_values(extra)
        if style != "global":
            return (
                "<style>\n"
                "  .md-typeset p.reference + p.reference {\n"
                f"    margin-top: {spacing_european} !important;\n"
                "  }\n"
                "</style>"
            )
        return (
            "<style>\n"
            "  .md-typeset p.reference {\n"
            f"    padding-left: {indent_global} !important;\n"
            f"    text-indent: -{indent_global} !important;\n"
            "  }\n"
            "  .md-typeset p.reference + p.reference {\n"
            f"    margin-top: {spacing_global} !important;\n"
            "  }\n"
            "</style>"
        )

    @env.macro  # type: ignore[untyped-decorator]
    def pdk_acronym_style() -> str:
        """Controls the layout of `.acronym` paragraphs on an acronyms page
        - same tight spacing as the references page's default "european"
        look, and the same `project.extra.reference_spacing_european`
        setting (see `pdk_reference_style()` above), since neither the acronym
        nor glossary list has a "global"-style alternative to switch to.
        Usage: place `{{ pdk_acronym_style() }}` once near the top of the
        acronyms page."""
        extra = config.get("extra") or {}
        _, spacing_european, _, _ = reference_style_values(extra)
        return (
            "<style>\n"
            "  .md-typeset p.acronym + p.acronym {\n"
            f"    margin-top: {spacing_european} !important;\n"
            "  }\n"
            "</style>"
        )

    @env.macro  # type: ignore[untyped-decorator]
    def pdk_glossary_style() -> str:
        """Controls the layout of `.glossary` paragraphs on a glossary page
        - see `pdk_acronym_style()` above, same reasoning. Usage: place
        `{{ pdk_glossary_style() }}` once near the top of the glossary page."""
        extra = config.get("extra") or {}
        _, spacing_european, _, _ = reference_style_values(extra)
        return (
            "<style>\n"
            "  .md-typeset p.glossary + p.glossary {\n"
            f"    margin-top: {spacing_european} !important;\n"
            "  }\n"
            "</style>"
        )

    def legacy_alias(name: str, replacement: Callable[..., str]) -> Any:
        def old_macro(*args: Any, **kwargs: Any) -> str:
            if name not in _warned_legacy_macros:
                _warned_legacy_macros.add(name)
                warnings.warn(
                    f"Prodockit macro {name}() is deprecated; use pdk_{name}() instead.",
                    FutureWarning,
                    stacklevel=2,
                )
            return replacement(*args, **kwargs)

        old_macro.__name__ = name
        return env.macro(old_macro)

    legacy_alias("heading_counter_reset", pdk_heading_counter_reset)
    legacy_reference_style = legacy_alias("reference_style", pdk_reference_style)
    legacy_alias("acronym_style", pdk_acronym_style)
    legacy_alias("glossary_style", pdk_glossary_style)
    # Zensical 0.0.68 puts project.extra variables ahead of registered macros.
    # Preserve the callable legacy alias despite extra.reference_style's value.
    env.variables["reference_style"] = legacy_reference_style
