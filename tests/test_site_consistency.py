# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Regression checks for beginner routing and consistent public documentation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped, unused-ignore]
from click.testing import CliRunner

from prodockit.cli import main
from prodockit.pdf.runtime_config import load_pdf_runtime_config
from prodockit.template_sync import read_config

ROOT = Path(__file__).resolve().parent.parent


def _text(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def _nav() -> list[Any]:
    return read_config(_text("zensical.toml"))["project"]["nav"]


def _paths(items: list[Any]) -> list[str]:
    paths: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        value = next(iter(item.values()))
        if isinstance(value, list):
            paths.extend(_paths(value))
        else:
            paths.append(value)
    return paths


def _labelled_paths(items: list[Any]) -> list[tuple[str, str]]:
    paths: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        label, value = next(iter(item.items()))
        if isinstance(value, list):
            paths.extend(_labelled_paths(value))
        else:
            paths.append((label, value))
    return paths


def test_every_navigated_page_except_home_has_an_icon() -> None:
    for relative_path in _paths(_nav()):
        if relative_path == "index.md":
            continue
        text = _text(f"docs/{relative_path}")
        parts = text.split("---", 2)
        assert len(parts) == 3 and not parts[0], relative_path
        metadata = yaml.safe_load(parts[1])
        assert isinstance(metadata, dict), relative_path
        icon = metadata.get("icon")
        assert isinstance(icon, str) and icon.strip(), relative_path


def test_home_page_hero_title_is_not_numbered() -> None:
    home = _text("docs/index.md")

    assert '{: .cover-hero-title .unnumbered }' in home


def test_git_host_content_tabs_use_brand_icons() -> None:
    checked = 0
    for page in (ROOT / "docs").rglob("*.md"):
        for line in page.read_text(encoding="utf-8").splitlines():
            match = re.match(r'^\s*=== "([^"]+)"$', line)
            if match is None:
                continue
            label = match.group(1)
            for host, icon in (
                ("GitHub", ":fontawesome-brands-github:"),
                ("GitLab", ":fontawesome-brands-gitlab:"),
            ):
                if host in label:
                    checked += 1
                    assert label.startswith(icon), (page, label)
    assert checked > 10


def test_home_page_hero_does_not_force_a_full_viewport() -> None:
    stylesheet = _text("docs/stylesheets/pdk.css")
    hero = stylesheet.split(".cover-hero {", 1)[1].split("}", 1)[0]
    graphic = stylesheet.split(".cover-hero-graphic {", 1)[1].split("}", 1)[0]

    assert "align-items: flex-start" in hero
    assert "min-height: 0" in hero
    assert "100vh" not in hero
    assert "max-width: min(540px, 44vw)" in graphic


def test_every_navigated_page_resets_its_heading_counter_from_nav() -> None:
    macro = "{{ pdk_heading_counter_reset(page) }}"

    for relative_path in _paths(_nav()):
        text = _text(f"docs/{relative_path}")
        body = text.split("---", 2)[2]
        assert body.startswith(f"\n\n{macro}\n\n"), relative_path
        assert re.findall(rf"^{re.escape(macro)}$", text, re.MULTILINE) == [macro], relative_path


def test_nav_page_labels_follow_continuous_heading_numbers() -> None:
    labelled_paths = _labelled_paths(_nav())
    top_level_labels = [next(iter(item)) for item in _nav() if isinstance(item, dict)]

    assert labelled_paths[0] == ("Home", "index.md")
    for number, (label, _relative_path) in enumerate(labelled_paths[1:], 1):
        assert label.startswith(f"{number}. "), label
    assert "About" in top_level_labels
    assert not any(re.match(r"^\d+\. ", label) for label in top_level_labels)


def test_reference_site_enables_website_heading_numbering() -> None:
    config = read_config(_text("zensical.toml"))["project"]

    assert config["extra"]["heading_numbering"] is True
    assert config["extra"]["website_heading_numbering"] is True
    assert config["extra_css"] == [
        "stylesheets/pdk.css",
        "stylesheets/branding.css",
        "stylesheets/extra.css",
        "stylesheets/carousel-photos.css",
    ]
    assert load_pdf_runtime_config(ROOT / "zensical.toml").pdf_values[
        "pdf_extra_css"
    ] == [
        "stylesheets/pdk-pdf.css",
        "stylesheets/print.css",
    ]
    assert config["extra_javascript"] == [
        "javascripts/pdk.js",
        "javascripts/mathjax.js",
        "https://unpkg.com/mathjax@3/es5/tex-mml-chtml.js",
        "javascripts/extra.js",
    ]
    assert "config.extra.website_heading_numbering == false" in _text("overrides/main.html")


def test_content_tabs_have_a_persistent_border_and_theme_hover_shadow() -> None:
    stylesheet = _text("docs/stylesheets/pdk.css")

    tab_set = stylesheet.split(".md-typeset .tabbed-set {", 1)[1].split("}", 1)[0]
    interaction = stylesheet.split(
        ".md-typeset .tabbed-set:hover,\n.md-typeset .tabbed-set:focus-within {", 1
    )[1].split("}", 1)[0]
    assert "border: 0.025rem solid var(--md-typeset-table-color);" in tab_set
    assert "border-radius: 0.4rem;" in tab_set
    assert "transition: box-shadow 125ms;" in tab_set
    assert "box-shadow: var(--md-shadow-z1);" in interaction
    labels = stylesheet.split(".md-typeset .tabbed-labels {", 1)[1].split("}", 1)[0]
    assert "border-bottom: 0.025rem solid var(--md-typeset-table-color);" in labels
    assert "box-shadow: none;" in labels
    selected = stylesheet.split(
        ".md-typeset .tabbed-labels::after {", 1
    )[1].split("}", 1)[0]
    assert "width: var(--md-indicator-width);" in selected
    assert "border-radius: 0.4rem 0.4rem 0 0;" in selected
    assert "rgba(var(--prodockit-table-shade-rgb), 0.03)" in selected
    assert "transform: translateX(var(--md-indicator-x));" in selected
    block = stylesheet.split(".md-typeset .tabbed-block {", 1)[1].split("}", 1)[0]
    assert "padding: 0.6rem;" in block


def test_copy_button_is_visible_without_losing_its_hover_colour() -> None:
    stylesheet = _text("docs/stylesheets/pdk.css")

    resting = stylesheet.split(
        '.md-code__button[data-md-type="copy"] {', 1
    )[1].split("}", 1)[0]
    hover = stylesheet.split(
        '.md-code__button[data-md-type="copy"]:hover {', 1
    )[1].split("}", 1)[0]
    assert "color: var(--md-default-fg-color--light);" in resting
    assert "color: var(--md-accent-fg-color);" in hover


def test_reference_site_keeps_shared_rules_out_of_author_overrides() -> None:
    managed = _text("docs/stylesheets/pdk.css")
    branding = _text("docs/stylesheets/branding.css")
    author_owned = _text("docs/stylesheets/extra.css")

    assert ".documentation-diagram" in managed
    assert "logo_white.png" not in managed
    assert "logo_black.png" not in managed
    assert 'content: url("../assets/logo_white.png")' in branding
    assert 'content: url("../assets/logo_black.png")' in branding
    assert author_owned.startswith(
        "/* Add project-specific website and PDF styles below this line. */\n"
    )
    assert ".homebrew-button" in author_owned


def test_reference_site_enables_native_glightbox_without_duplicate_captions() -> None:
    config = read_config(_text("zensical.toml"))["project"]
    glightbox = config["markdown_extensions"]["zensical"]["extensions"]["glightbox"]

    assert glightbox["auto"] is True
    assert glightbox["auto_themed"] is True
    assert glightbox["auto_caption"] is False


def test_reference_site_is_reusable_without_canonical_analytics() -> None:
    config = read_config(_text("zensical.toml"))["project"]
    extra = config["extra"]

    assert "analytics" not in extra
    assert "consent" not in extra
    assert "#__consent" not in config["copyright"]

    footer = _text("overrides/partials/copyright.html")
    assert "{% if config.extra.analytics %}" in footer
    assert 'href="#__consent"' in footer


def test_reference_site_fails_when_a_macro_cannot_render() -> None:
    config = read_config(_text("zensical.toml"))["project"]
    macros = config["markdown_extensions"]["zensical"]["extensions"]["macros"]

    assert macros["on_error_fail"] is True
    guide = _text("docs/macros.md")
    assert guide.count("on_error_fail = true") == 3
    assert "allowing a broken site to be published" in guide


def test_get_started_routes_authors_to_authoring_and_publishing() -> None:
    introduction = _text("docs/gettingstarted.md")
    choices = _text("docs/choosing-installation.md")
    publishing = _text("docs/publishing.md")

    assert "Start with the [maintenance cycle]" not in introduction
    assert "[Prepare to install](installation.md)" in choices
    assert "grid cards installation-route-grid" in choices
    assert choices.count(".md-button--primary .installation-route-button") == 3
    assert "[Authoring reference](authoring.md)" in publishing
    assert "[command-line reference](command-line.md)" in publishing


def test_install_choice_starts_with_a_basic_install() -> None:
    choices = _text("docs/choosing-installation.md")
    basic, detailed = re.findall(r"^## (.+)$", choices, flags=re.MULTILINE)
    assert basic == "A basic Prodockit install {: #install-prodockit }"
    assert detailed == "Detailed installation routes {: #choose-an-installation-path }"
    quick = choices.split(f"## {basic}\n", 1)[1].split(f"## {detailed}\n", 1)[0]

    assert "Python 3.14 is installed" in quick
    assert "https://zensical.org/docs/get-started/" in quick
    assert "project's virtual environment" in quick
    assert "environment is active" in quick
    assert "python -m pip install --upgrade prodockit" in quick
    assert "zensical new ." not in quick
    assert "pdk adopt --apply" not in quick
    assert '[project.markdown_extensions."prodockit.tables"]' in quick
    assert '[project.markdown_extensions."pymdownx.blocks.caption"]' in quick
    assert 'extra_css = ["stylesheets/pdk.css"]' in quick
    assert 'source = "pdk.css"' in quick
    assert 'target = "docs/stylesheets/pdk.css"' in quick
    assert "pdk shared-files --apply\npdk shared-files --check" in quick
    assert "For optional local PDF generation" in quick
    assert "brew install pango\n" in quick
    assert "winget install OpenJS.NodeJS.LTS" not in quick
    assert "libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0\n" in quick
    assert "including Node.js for MathJax" in quick
    assert "pdk pdf --prepare all" in quick
    assert "Skip this on Windows ARM64" in quick
    assert "zensical build --clean --strict" in quick
    assert "pdk pdf       # optional if PDF generation is used" in quick
    assert "zensical serve" in quick
    assert quick.index("zensical build --clean --strict") < quick.index(
        "pdk pdf       # optional if PDF generation is used"
    ) < quick.index("zensical serve")
    assert "[section 2.2](#choose-an-installation-path)" in quick


def test_introduction_offers_an_optional_tracking_free_support_link() -> None:
    introduction = _text("docs/gettingstarted.md")

    assert "## Support prodockit" in introduction
    assert "https://buymeacoffee.com/buckwem" in introduction
    assert "software and online services used to" in introduction
    assert "develop, test, and publish prodockit" in introduction
    assert ".md-button .md-button--primary" in introduction
    assert "<script" not in introduction
    assert "cdn.buymeacoffee.com" not in introduction


def test_public_documentation_links_use_the_custom_domain() -> None:
    for relative_path in (
        "README.md",
        "pyproject.toml",
        "zensical.toml",
        "src/prodockit/__init__.py",
        "docs/pdf.md",
        "overrides/partials/copyright.html",
    ):
        text = _text(relative_path)
        assert "https://prodockit.org/" in text, relative_path
        assert "https://buckwem.github.io/prodockit-extensions/" not in text, relative_path


def test_command_reference_is_a_top_level_section() -> None:
    nav = _nav()
    authoring = next(item["Authoring reference"] for item in nav if "Authoring reference" in item)
    maintenance = next(item["Maintain prodockit"] for item in nav if "Maintain prodockit" in item)
    commands = next(item["Command reference"] for item in nav if "Command reference" in item)

    assert all("command-line.md" not in item.values() for item in authoring)
    assert all("command-line.md" not in item.values() for item in maintenance)
    assert {"36. Command overview": "command-line.md"} in commands
    assert {"37. Reading command output": "commands/output.md"} in commands
    assert {"38. Bootstrap": "commands/bootstrap.md"} in commands
    assert {"39. Diagnostics": "commands/diag.md"} in commands
    assert "document authors" in _text("docs/command-line.md")


def test_bootstrap_documents_current_hosts_and_local_config() -> None:
    guide = _text("docs/devcons/bootstrap.md")

    assert "github.com is declared but not yet supported" not in guide
    assert "currently implements gitlab.surrey.ac.uk only" not in guide
    for phrase in ("gitlab.surrey.ac.uk", "GitHub.com", "GitLab.com", ".pdkboot.toml", "--config"):
        assert phrase in guide


def test_bootstrap_config_help_describes_the_real_default() -> None:
    result = CliRunner().invoke(main, ["bootstrap", "--help"])

    assert result.exit_code == 0
    assert ".pdkboot.toml" in result.output
    assert "user config directory" not in result.output


def test_authoring_navigation_uses_consistent_sentence_case() -> None:
    authoring = next(item["Authoring reference"] for item in _nav() if "Authoring reference" in item)
    labels = [re.sub(r"^\d+\. ", "", next(iter(item))) for item in authoring]

    assert labels == [
        "Overview",
        "Headings",
        "Cross-references",
        "Hand-written citations and references",
        "Acronyms and glossary",
        "Tables",
        "Directory trees",
        "Numbered steps",
        "Image hotspots",
        "Card carousel",
        "BibTeX bibliography",
        "Index (PDF only)",
        "Website macros",
        "Page update dates",
        "Generate a PDF",
        "Stylesheets",
        "Festive overlay",
    ]


def test_ci_page_does_not_present_maintainer_topics_to_authors() -> None:
    guide = _text("docs/devcons/continuous-integration.md")

    assert "## Maintainer topics live under Maintain prodockit" not in guide
    for anchor in ("ci-release-numbering", "ci-pandoc-version", "ci-gitlab-ci"):
        assert f'id="{anchor}"' in guide


def test_advanced_authoring_sections_include_markdown_and_result() -> None:
    required_sections = {
        "docs/extensions/steps.md": ("Continue numbering after a break", "Add an id or other HTML attributes"),
        "docs/extensions/tree.md": ("Configure indentation and icons",),
        "docs/extensions/citations.md": ("Cite a source before its full reference", "Fix a missing citation"),
        "docs/extensions/glossary.md": ("Use a term before its definition", "Fix a missing term", "Keep acronyms and glossary terms on separate pages"),
        "docs/extensions/tables.md": ("Use more than one header row", "Merge cells", "Rotate headings"),
        "docs/extensions/headings.md": ("Number appendices", "Leave a heading unnumbered"),
    }

    for relative_path, headings in required_sections.items():
        text = _text(relative_path)
        for heading in headings:
            match = re.search(
                rf"^###? {re.escape(heading)}[^\n]*\n(?P<body>.*?)(?=^## |^### |\Z)",
                text,
                re.MULTILINE | re.DOTALL,
            )
            assert match is not None, f"{relative_path}: missing section {heading!r}"
            body = match.group("body")
            assert '"Markdown"' in body, f"{relative_path}: {heading!r} has no Markdown example"
            assert '"Result"' in body, f"{relative_path}: {heading!r} has no rendered result"
