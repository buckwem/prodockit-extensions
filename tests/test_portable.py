# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Bounded source compilation, public CLI integration and reversible switching."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup
from click.testing import CliRunner
from PIL import Image
from real_sites.harness import serve as serve_static_site

import prodockit
from prodockit.cli import main
from prodockit.portable import PortableError
from prodockit.portable.compiler import scan
from prodockit.portable.manifest import read_manifest, write_manifest
from prodockit.portable.project import Prepared, build, prepare, validate


@pytest.fixture
def disable_private_context(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    guard = Path(__file__).resolve().parent / "fixtures/portable/private_context_disabled"

    def activate() -> None:
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(guard), os.environ["PYTHONPATH"])))
        checked = subprocess.run(
            [
                sys.executable, "-c",
                "import sys; assert sys.modules['sitecustomize'].PRIVATE_CONTEXT_DISABLED",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert checked.returncode == 0, checked.stderr

    return activate


@pytest.fixture
def portable_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    package_root = Path(prodockit.__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(package_root))
    config = tmp_path / "zensical.toml"
    config.write_text(
        """[project]
site_name = "Portable prototype"
site_url = "https://example.test/manual/"
nav = [{Home = "index.md"}, {Guide = "guide/install.md"}, {References = "references.md"}]
[project.theme]
font = false
[project.markdown_extensions.attr_list]
[project.markdown_extensions.toc]
permalink = true
[project.markdown_extensions.tables]
[project.markdown_extensions."prodockit.headings"]
numbering = "continuous"
[project.markdown_extensions."prodockit.refs"]
[project.markdown_extensions.pymdownx.superfences]
custom_fences = [
  {name = "image-hotspots", class = "image-hotspots", format = "prodockit.image_hotspots.format_hotspots"},
  {name = "mermaid", class = "mermaid"},
]
""",
        encoding="utf-8",
    )
    (tmp_path / "docs/guide").mkdir(parents=True)
    (tmp_path / "docs/assets").mkdir()
    (tmp_path / "docs/index.md").write_text(
        r"""# Home {: #home .unnumbered }

See \ref{installation} and \autoref{installation}.

Literal `\ref{not-a-target}` and escaped \\ref{not-a-target}.

```markdown
\ref{also-not-a-target}
```

| Name | Value |
| --- | --- |
| Example | Unchanged table |
""",
        encoding="utf-8",
    )
    (tmp_path / "docs/guide/install.md").write_text(
        r"""# Setup

## Installation

Same page: \ref{installation}. Back: \ref{home}.

```image-hotspots
image: ../assets/map.png
alt: Example map
hotspots:
  - {label: Installation, href: '#installation', rect: [0, 0, 100, 50]}
  - {label: Home, href: '../index.md#home', rect: [100, 50, 100, 50]}
```
""",
        encoding="utf-8",
    )
    (tmp_path / "docs/references.md").write_text(
        "# References {: .unnumbered }\n", encoding="utf-8"
    )
    Image.new("RGB", (200, 100)).save(tmp_path / "docs/assets/map.png")
    return config


def _article(path: Path) -> BeautifulSoup:
    return BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")


@pytest.mark.parametrize(
    ("directory_urls", "offline"),
    [(True, False), (False, False), (False, True)],
    ids=["clean-subpath", "flat-subpath", "offline-flat-export"],
)
def test_both_build_modes_export_a_relocatable_site(
    portable_project: Path, directory_urls: bool, offline: bool,
) -> None:
    root = portable_project.parent
    prefix = "products/manual/"
    canonical = f"https://example.test/{prefix}"
    config = portable_project.read_text(encoding="utf-8").replace(
        'site_url = "https://example.test/manual/"',
        f'site_url = "{canonical}"\nuse_directory_urls = {str(directory_urls).lower()}',
    )
    portable_project.write_text(config, encoding="utf-8")
    runner = CliRunner()
    build_options = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = runner.invoke(main, build_options)
    assert ordinary.exit_code == 0, ordinary.output
    portable = runner.invoke(main, ["--portable", *build_options])
    assert portable.exit_code == 0, portable.output
    manifests = [
        Path(line.removeprefix("Manifest: ")) for line in portable.output.splitlines()
        if line.startswith("Manifest: ")
    ]
    assert len(manifests) == 1, portable.output
    original_png = (root / "docs/assets/map.png").read_bytes()

    def verify_export(base_url: str) -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = urllib.parse.urlsplit(base_url)

        def local_parts(url: str) -> urllib.parse.SplitResult:
            parts = urllib.parse.urlsplit(url)
            assert (parts.scheme, parts.netloc) == (base.scheme, base.netloc), url
            assert parts.path.startswith(base.path), url
            return parts

        def read(url: str) -> bytes:
            local_parts(url)
            with opener.open(urllib.parse.urldefrag(url)[0], timeout=3) as response:
                local_parts(response.geturl())
                return response.read()

        home_url = urllib.parse.urljoin(base_url, "index.html" if offline else "")
        guide_route = "guide/install/" if directory_urls else "guide/install.html"
        guide_url = urllib.parse.urljoin(base_url, guide_route)
        home = BeautifulSoup(read(home_url), "html.parser")
        link = home.select_one("a.prodockit-ref")
        assert link is not None and link.get_text() == "1.1 Installation"
        destination = urllib.parse.urljoin(home_url, link["href"])
        assert destination == guide_url + "#installation"
        guide = BeautifulSoup(read(destination), "html.parser")
        assert guide.select_one("#installation") is not None
        back = guide.select_one('a.prodockit-ref[href$="#home"]')
        assert back is not None
        home_back = urllib.parse.urljoin(guide_url, back["href"])
        assert local_parts(home_back).fragment == "home"
        assert BeautifulSoup(read(home_back), "html.parser").select_one("#home") is not None
        assert guide.select_one('link[rel="canonical"]')["href"] == canonical + guide_route

        nav_targets = {
            urllib.parse.urljoin(home_url, anchor["href"])
            for anchor in home.select("nav a[href]")
        }
        assert guide_url in nav_targets
        hotspot_image = guide.select_one("figure.pdk-hotspots img")
        assert hotspot_image is not None
        assert read(urllib.parse.urljoin(guide_url, hotspot_image["src"])) == original_png
        styles = guide.select('link[rel="stylesheet"][href]')
        scripts = guide.select("script[src]")
        assert styles and scripts
        asset_urls = [style["href"] for style in styles] + [script["src"] for script in scripts]
        for asset_url in asset_urls:
            assert read(urllib.parse.urljoin(guide_url, asset_url))
        search_index = json.loads(read(urllib.parse.urljoin(base_url, "search.json")))
        assert any(
            item["title"] == "Installation"
            and urllib.parse.urljoin(base_url, item["location"]) == destination
            for item in search_index["items"]
        )

    for name, site in (("ordinary", root / "site"), ("portable", manifests[0].parent / "site")):
        # Copy only the published files so the checks exercise a static export.
        host_root = root / f"export-{name}"
        deployed = host_root / ("relocated-folder" if offline else prefix)
        shutil.copytree(site, deployed)
        if offline:
            verify_export(deployed.as_uri() + "/")
        else:
            with serve_static_site(host_root) as origin:
                verify_export(f"{origin}/{prefix}")


def test_portable_keeps_unused_mkdocstrings_configuration(portable_project: Path) -> None:
    from prodockit.project_config import load_project_config

    with portable_project.open("a", encoding="utf-8") as file:
        file.write('\n[project.plugins.mkdocstrings.handlers.python]\npaths = ["src"]\n')
    source = portable_project.parent / "docs/index.md"
    authored = source.read_text(encoding="utf-8") + "\n```markdown\n::: example.api\n```\n"
    source.write_text(authored, encoding="utf-8")
    prepared = prepare(str(portable_project))
    original = load_project_config(portable_project).project
    generated = load_project_config(prepared.config).project
    assert generated["plugins"] == original["plugins"]
    assert "\n::: example.api\n" in (prepared.config.parent / "docs/index.md").read_text()
    source.write_text(authored + "\n### ::: example.api\n", encoding="utf-8")
    line = len(authored.splitlines()) + 2
    with pytest.raises(PortableError, match=rf"index\.md:{line}: generated API documentation"):
        prepare(str(portable_project))


@pytest.mark.parametrize("directory_urls", [True, False])
def test_glossary_links_match_in_both_build_modes(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, directory_urls: bool
) -> None:
    config = portable_project.read_text().replace(
        "[project]", f"[project]\nuse_directory_urls = {str(directory_urls).lower()}"
    )
    portable_project.write_text(config + '\n[project.markdown_extensions."prodockit.glossary"]\n')
    root = portable_project.parent
    guide = root / "docs/guide/install.md"
    refs = root / "docs/references.md"
    guide.write_text(
        guide.read_text() + '\nUse \\gls{data} and \\gls{local}. Literal `\\gls{literal}`.\n'
        '\n**Local term** with example `{: #fake data-term="Literal" }`.\n'
        '{: #local .glossary data-term="Local term" }\n',
        encoding="utf-8",
    )
    refs.write_text(
        refs.read_text()
        + '\n**Data**.\n{: #data .glossary data-term="R&amp;D café" title="See this" }\n',
        encoding="utf-8",
    )
    originals = {path: path.read_bytes() for path in (guide, refs, portable_project)}

    def rendered(site: Path) -> tuple[list[tuple[str, str]], str]:
        guide_html = "guide/install/index.html" if directory_urls else "guide/install.html"
        refs_html = "references/index.html" if directory_urls else "references.html"
        page = _article(site / guide_html)
        assert any(code.get_text() == r"\gls{literal}" for code in page.select("code"))
        target = _article(site / refs_html).select_one("p#data.glossary")
        assert target is not None and target["title"] == "See this"
        assert not target.has_attr("data-term")
        return [(a["href"], a.get_text()) for a in page.select("a.prodockit-gls")], str(target)

    cmd = ["build", "-f", str(portable_project), "--strict", "--clean"]
    normal = CliRunner().invoke(main, cmd)
    assert normal.exit_code == 0, normal.output
    expected = rendered(root / "site")
    forward = "../../references/" if directory_urls else "../references.html"
    assert expected[0] == [(forward + "#data", "R&D café"), ("#local", "Local term")]
    guard = root / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import prodockit.glossary\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('legacy glossary adapter was called')\n"
        "prodockit.glossary.GlossaryExtension.extendMarkdown = forbidden\n",
        encoding="utf-8",
    )
    with monkeypatch.context() as isolated:
        isolated.setenv("PYTHONPATH", str(guard) + os.pathsep + os.environ["PYTHONPATH"])
        prepared = build(str(portable_project))
    assert rendered(prepared.site) == expected
    result = CliRunner().invoke(main, cmd)
    assert result.exit_code == 0, result.output
    assert rendered(root / "site") == expected
    assert all(path.read_bytes() == data for path, data in originals.items())


@pytest.mark.parametrize(
    ("authored", "message"),
    [
        ("\\gls{absent}", "unresolved glossary term 'absent'"),
        ('- **Nested**\n  {: #nested data-term="Nested" }', "top-level paragraph"),
        ('# Heading {: #heading data-term="Heading" }', "top-level paragraph"),
        ('Text\n{: #term data-term="A *term*" }', "attributes were not parsed as authored"),
        ('First\n{: #term data-term="One" }\n\nSecond\n{: #term data-term="Two" }',
         "duplicate glossary term 'term'"),
    ],
)
def test_portable_glossary_refuses_invalid_or_unqualified_input(
    portable_project: Path, authored: str, message: str
) -> None:
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions."prodockit.glossary"]\n')
    page = portable_project.parent / "docs/references.md"
    page.write_text(authored + "\n", encoding="utf-8")
    with pytest.raises(PortableError, match=r"references\.md:\d+: .*" + message):
        prepare(str(portable_project))


@pytest.mark.parametrize("directory_urls", [True, False])
def test_manual_citation_groups_match_in_both_build_modes(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, directory_urls: bool
) -> None:
    config = portable_project.read_text().replace(
        "[project]", f"[project]\nuse_directory_urls = {str(directory_urls).lower()}"
    )
    portable_project.write_text(
        config + '\n[project.markdown_extensions."prodockit.citations"]\n'
        '\n[project.markdown_extensions."prodockit.glossary"]\n'
    )
    root = portable_project.parent
    guide = root / "docs/guide/install.md"
    refs = root / "docs/references.md"
    guide.write_text(
        guide.read_text() + '\nSee \\citeref{study, local, study} and \\gls{study}. '
        'Literal `\\citeref{literal}`.\n'
        '\n**Local work**.\n{: #local .reference data-cite-text="Local, 2025" }\n',
        encoding="utf-8",
    )
    refs.write_text(
        refs.read_text()
        + '\n**Study**.\n{: #study .reference data-cite-text="R&amp;D, 2026" data-term="Study" }\n',
        encoding="utf-8",
    )
    paths = [guide, refs, portable_project]
    originals = [path.read_bytes() for path in paths]

    def rendered(site: Path) -> tuple[str, list[tuple[str, str]], str]:
        guide_html = "guide/install/index.html" if directory_urls else "guide/install.html"
        refs_html = "references/index.html" if directory_urls else "references.html"
        page = _article(site / guide_html)
        assert any(code.get_text() == r"\citeref{literal}" for code in page.select("code"))
        target = _article(site / refs_html).select_one("p#study.reference")
        assert target is not None and not target.has_attr("data-cite-text")
        assert not target.has_attr("data-term")
        group = page.select_one("span.prodockit-cite")
        assert group is not None
        items = [(anchor["href"], anchor.get_text()) for anchor in group.select("a")]
        term = page.select_one("a.prodockit-gls")
        assert term is not None and term.get_text() == "Study"
        return group.get_text(), items, term["href"]

    runner = CliRunner()
    cmd = ["build", "-f", str(portable_project), "--strict", "--clean"]
    normal = runner.invoke(main, cmd)
    assert normal.exit_code == 0, normal.output
    expected = rendered(root / "site")
    forward = "../../references/#study" if directory_urls else "../references.html#study"
    assert expected == (
        "[R&D, 2026; Local, 2025; R&D, 2026]",
        [(forward, "R&D, 2026"), ("#local", "Local, 2025"), (forward, "R&D, 2026")],
        forward,
    )

    guard = root / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import prodockit.citations\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('legacy citation adaptor was called')\n"
        "prodockit.citations.CitationsExtension.extendMarkdown = forbidden\n",
        encoding="utf-8",
    )
    with monkeypatch.context() as isolated:
        isolated.setenv("PYTHONPATH", str(guard) + os.pathsep + os.environ["PYTHONPATH"])
        prepared = build(str(portable_project))
    assert rendered(prepared.site) == expected
    normal = runner.invoke(main, cmd)
    assert normal.exit_code == 0, normal.output
    assert rendered(root / "site") == expected
    assert [path.read_bytes() for path in paths] == originals


def test_citations_and_glossary_links_in_native_tabs_match_both_modes(portable_project: Path) -> None:
    root = portable_project.parent
    guide = root / "docs/guide/install.md"
    with portable_project.open("a", encoding="utf-8") as config:
        config.write(
            '\n[project.markdown_extensions."prodockit.citations"]\n'
            '[project.markdown_extensions."prodockit.glossary"]\n'
            '[project.markdown_extensions.pymdownx.tabbed]\n'
        )
    authored = r"""# Guide

## Installation

=== "Markdown"

    ```markdown
    \citeref{literal} and \gls{literal}
    {: #literal .reference data-cite-text="Literal" }
    ```

=== "Result"

    A wrapped paragraph
    uses a \gls{sheet}, citing \citeref{study} before their definitions.

    **A study** with a wrapped
    definition paragraph.
    {: #study .reference data-cite-text="R&amp;D, 2026" }

    **A style sheet** controls the
    appearance of the document.
    {: #sheet .glossary data-term="Styles &amp; colours" }
""".replace("\n", "\r\n")
    guide.write_bytes(authored.encode("utf-8"))
    runner = CliRunner()
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    relpath = Path("guide/install/index.html")
    expected = _article(root / "site" / relpath).select_one(".tabbed-set")
    actual = _article(prepared.site / relpath).select_one(".tabbed-set")
    assert actual == expected
    citation = actual.select_one(".prodockit-cite-resolved")
    assert citation["href"] == "#study"
    assert citation.get_text() == "R&D, 2026"
    assert actual.select_one("p#study.reference").get_text(" ", strip=True) == (
        "A study with a wrapped\ndefinition paragraph."
    )
    assert actual.select_one("p#study")["class"] == ["reference"]
    assert not actual.select_one("p#study").has_attr("data-cite-text")
    term = actual.select_one("a.prodockit-gls")
    assert term["href"] == "#sheet"
    assert term.get_text() == "Styles & colours"
    definition = actual.select_one("p#sheet.glossary")
    assert definition.select_one("strong").get_text() == "A style sheet"
    assert not definition.has_attr("data-term")
    assert r"\citeref{literal} and \gls{literal}" in actual.select_one("pre").get_text()
    entries = read_manifest(prepared.manifest)["pages"]["guide/install.md"]["source_map"]
    assert [
        authored[entry["source_start"]["offset"]:entry["source_end"]["offset"]]
        for entry in entries
        if entry["kind"] in {"citeref", "citation-definition", "gls", "glossary-definition"}
    ] == [
        r"\gls{sheet}", r"\citeref{study}",
        '{: #study .reference data-cite-text="R&amp;D, 2026" }',
        '{: #sheet .glossary data-term="Styles &amp; colours" }',
    ]
    validate(prepared, require_receipt=True)
    assert guide.read_bytes() == authored.encode("utf-8")


@pytest.mark.parametrize(
    ("authored", "message"),
    [
        ("\\citeref{missing}", "unresolved citation key 'missing'"),
        ("\\citeref{ , }", "give the citation at least one key"),
        ('- **Nested**\n  {: #nested data-cite-text="Nested" }', "top-level paragraph"),
        (
            'First\n{: #one data-cite-text="One" }\n\nSecond\n{: #one data-cite-text="Two" }',
            "duplicate citation key 'one'",
        ),
    ],
)
def test_portable_manual_citations_report_authored_location(
    portable_project: Path, authored: str, message: str
) -> None:
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions."prodockit.citations"]\n')
    page = portable_project.parent / "docs/references.md"
    page.write_text(authored + "\n", encoding="utf-8")
    with pytest.raises(PortableError, match=r"references\.md:\d+: .*" + message):
        prepare(str(portable_project))


@pytest.mark.parametrize(("directory_urls", "appendix"), [(True, False), (False, True)])
def test_portable_caption_parity(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, directory_urls: bool, appendix: bool
) -> None:
    root = portable_project.parent
    config = portable_project.read_text().replace(
        "[project]", f"[project]\nuse_directory_urls = {str(directory_urls).lower()}"
    )
    portable_project.write_text(
        config + '''
[project.markdown_extensions."pymdownx.blocks.caption"]
types = [
  { name = "figure-caption", prefix = "{}.", classes = "prodockit-figure-caption" },
  { name = "table-caption", prefix = "{}.", classes = "prodockit-table-caption" },
]
''',
        encoding="utf-8",
    )
    home = root / "docs/index.md"
    home.write_text(
        '# Home {: #home }\n\nSee \\ref{fig-list-one}, \\autoref{fig-list-two} and \\ref{tab-results}.\n',
        encoding="utf-8",
    )
    source = root / "docs/guide/install.md"
    body = """# Setup

![First](../assets/map.png)
/// figure-caption
Unlabelled figure
///

1. Inspect the first figure.

    ![First](../assets/map.png){ width="65%" }
    /// figure-caption | #fig-list-one
    First nested figure
    ///

2. Inspect the second figure.

    ![Second](../assets/map.png)
    /// figure-caption
        attrs: {id: fig-list-two}

    Second nested figure
    ///

| Name | Value |
| --- | --- |
| Result | 12 |
/// table-caption | <
    attrs: {id: tab-results}

Results table
///

```markdown
/// figure-caption | #literal
This is a code example.
///
```
"""
    front = "---\nis_appendix: true\n---\n\n" if appendix else ""
    source.write_text(front + body, encoding="utf-8")
    originals = {path: path.read_bytes() for path in (portable_project, home, source)}
    runner = CliRunner()
    ordinary = ["build", "-f", str(portable_project), "--clean", "--strict"]
    result = runner.invoke(main, ordinary)
    assert result.exit_code == 0, result.output

    def links(site: Path) -> list[tuple[str, str]]:
        return [
            (link["href"], link.get_text())
            for link in _article(site / "index.html").select(".prodockit-ref, .prodockit-autoref")
        ]

    chapter = "A" if appendix else "2"
    base = "guide/install/" if directory_urls else "guide/install.html"
    expected = [
        (base + "#fig-list-one", f"Figure {chapter}.2"),
        (base + "#fig-list-two", f"Figure {chapter}.3"),
        (base + "#tab-results", f"Table {chapter}.1"),
    ]
    assert links(root / "site") == expected
    guard = root / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import prodockit._zensical_page_context as context\n"
        "import prodockit.headings\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('legacy page context or heading processor was called')\n"
        "context._rendering_context = forbidden\n"
        "prodockit.headings.HeadingsTreeprocessor.run = forbidden\n",
        encoding="utf-8",
    )
    with monkeypatch.context() as isolated:
        isolated.setenv("PYTHONPATH", str(guard) + os.pathsep + os.environ["PYTHONPATH"])
        prepared = build(str(portable_project))
    assert links(prepared.site) == expected
    guide_file = "guide/install/index.html" if directory_urls else "guide/install.html"
    soup = _article(prepared.site / guide_file)
    figures = soup.select("figure.prodockit-figure-caption")
    assert len(figures) == 3
    assert [fig["id"] for fig in soup.select("ol li figure")] == ["fig-list-one", "fig-list-two"]
    assert "width: 65%;" in figures[1]["style"]
    old = _article(root / "site" / guide_file)
    assert figures[1]["style"] == old.select_one("#fig-list-one")["style"]
    assert soup.select_one("#tab-results").find(recursive=False).name == "figcaption"
    assert soup.select("article figure") == old.select("article figure")
    assert (prepared.site / "search.json").read_bytes() == (root / "site/search.json").read_bytes()
    assert soup.select_one("#literal") is None
    built = prepared.site / guide_file
    prefix = soup.select_one(".caption-prefix")
    assert prefix is not None
    prefix.string = "Figure 99.99."
    built.write_text(str(soup), encoding="utf-8")
    with pytest.raises(PortableError, match="prepared caption anchor or number changed"):
        validate(prepared)
    assert all(path.read_bytes() == data for path, data in originals.items())
    result = runner.invoke(main, ordinary)
    assert result.exit_code == 0, result.output
    assert links(root / "site") == expected


def test_caption_scanner_keeps_literal_code_and_rejects_manual_numbers() -> None:
    fixture = """    /// figure-caption | #literal
    An indented code example.
    ///

![Example](example.png)
/// figure-caption | 4 #manual
Manual number
///
"""
    page = scan("guide.md", fixture.rsplit("\n\n", 1)[0], caption_options={})
    assert not page.captions
    with pytest.raises(PortableError, match=r"guide\.md:6: custom caption numbering"):
        scan("guide.md", fixture, caption_options={})


def _enable_prodockit_tables(config: Path) -> None:
    with config.open("a", encoding="utf-8") as handle:
        handle.write('\n[project.markdown_extensions."prodockit.tables"]\n')


def test_table_layout_matches_without_private_page_context(portable_project: Path) -> None:
    root = portable_project.parent
    _enable_prodockit_tables(portable_project)
    source = root / "docs/index.md"
    source.write_text(
        source.read_text().replace(
            "| Name | Value |", '| Name {: width="30%" } | Value |'
        )
        + '\n```markdown\n| Example{: width="30%" } | Taken literally |\n```\n',
        encoding="utf-8",
    )
    original = {path: path.read_bytes() for path in (portable_project, source)}
    runner = CliRunner()
    ordinary = ["build", "-f", str(portable_project), "--clean", "--strict"]
    result = runner.invoke(main, ordinary)
    assert result.exit_code == 0, result.output
    expected = _article(root / "site/index.html").select_one("table")
    assert expected is not None and expected.select_one("colgroup col") is not None

    guard = root / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import prodockit.tables\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('legacy table source diagnostics were called')\n"
        "prodockit.tables.page_source = forbidden\n"
        "prodockit.tables.MalformedTableAttributePreprocessor.run = forbidden\n",
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as isolated:
        isolated.setenv("PYTHONPATH", str(guard) + os.pathsep + os.environ["PYTHONPATH"])
        prepared = build(str(portable_project))
    assert _article(prepared.site / "index.html").select_one("table") == expected
    result = runner.invoke(main, ordinary)
    assert result.exit_code == 0, result.output
    assert _article(root / "site/index.html").select_one("table") == expected
    assert all(path.read_bytes() == data for path, data in original.items())


def test_table_preparation_reports_authored_path_and_line(portable_project: Path) -> None:
    _enable_prodockit_tables(portable_project)
    root = portable_project.parent
    source = root / "docs/guide/install.md"
    source.write_bytes(
        b'---\r\ntitle: Guide\r\n---\r\n\r\n# Setup\r\n\r\n'
        b'| Name{: width="30%" } | Description |\r\n| --- | --- |\r\n'
    )
    with pytest.raises(PortableError, match=r"guide/install\.md:7: missing space"):
        prepare(str(portable_project))
    assert not list((root / ".pdk/portable/generations").iterdir())


def test_preparation_is_selective_and_deterministic(portable_project: Path) -> None:
    root = portable_project.parent
    original = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    first = prepare(str(portable_project))
    second = prepare(str(portable_project))
    assert first.config != second.config  # Independent, concurrent-safe generations.
    one_manifest, two_manifest = read_manifest(first.manifest), read_manifest(second.manifest)
    assert one_manifest.pop("generation") != two_manifest.pop("generation")
    assert one_manifest == two_manifest
    assert len(one_manifest["content_id"]) == 64
    for name in ("index.md", "guide/install.md", "references.md"):
        one = (first.config.parent / "docs" / name).read_text()
        assert one == (second.config.parent / "docs" / name).read_text()
    source = (first.config.parent / "docs/index.md").read_text()
    assert (
        '<a class="prodockit-ref" href="guide/install.md#installation">1.1 Installation</a>'
        in source
    )
    assert "Literal `\\ref{not-a-target}`" in source
    assert r"escaped \\ref{not-a-target}" in source
    assert "| Example | Unchanged table |" in source
    generated = first.config.read_text()
    assert "prodockit.refs" not in generated
    assert "format_hotspots" not in generated
    assert "mermaid" in generated
    assert "tables" in generated
    for path, contents in original.items():
        assert Path(path).read_bytes() == contents
    assert not (root / "site").exists()


@pytest.mark.parametrize("restore", [False, True])
def test_preparation_uses_captured_hotspot_bytes_during_edits(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, restore: bool,
) -> None:
    from prodockit.portable import project

    previous = prepare(str(portable_project))
    previous_bytes = previous.manifest.read_bytes()
    generations = set(previous.config.parent.parent.iterdir())
    image = portable_project.parent / "docs/assets/map.png"
    original = image.read_bytes()
    compile_pages = project.compile_pages

    def compile_while_edited(*args, **kwargs):
        Image.new("RGB", (400, 200)).save(image)
        result = compile_pages(*args, **kwargs)
        assert 'width="200"' in result[0]["guide/install.md"]
        if restore:
            image.write_bytes(original)
        return result

    monkeypatch.setattr(project, "compile_pages", compile_while_edited)
    if restore:
        prepared = prepare(str(portable_project))
        assert read_manifest(prepared.manifest)["content_id"] == read_manifest(
            previous.manifest
        )["content_id"]
    else:
        with pytest.raises(PortableError, match="changed during preparation"):
            prepare(str(portable_project))
        assert set(previous.config.parent.parent.iterdir()) == generations
    assert previous.manifest.read_bytes() == previous_bytes
    assert not (portable_project.parent / ".pdk/portable/lock").exists()


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="requires real Pandoc citeproc")
def test_bibliography_compiles_captured_external_dependency(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prodockit.portable import project

    root = portable_project.parent
    bib = root / "references.bib"
    original = b"@book{example, title={Captured title}, author={Doe, Jane}, year={2025}}\n"
    bib.write_bytes(original)
    with portable_project.open("a") as config:
        config.write('\n[project.markdown_extensions."prodockit.bibliography"]\n')
    with (root / "docs/references.md").open("a") as page:
        page.write("\n\\bibliography\n")
    compile_pages = project.compile_pages

    def compile_while_edited(*args, **kwargs):
        bib.write_bytes(original.replace(b"Captured title", b"Live changed title"))
        try:
            return compile_pages(*args, **kwargs)
        finally:
            bib.write_bytes(original)

    monkeypatch.setattr(project, "compile_pages", compile_while_edited)
    prepared = prepare(str(portable_project), pandoc=Path(shutil.which("pandoc")))
    manifest = read_manifest(prepared.manifest)
    captured = manifest["captured_inputs"][str(bib)]
    assert captured.startswith(".inputs/dependencies/")
    assert (prepared.config.parent / captured).read_bytes() == original
    rendered = (prepared.config.parent / "docs/references.md").read_text().lower()
    assert "captured title" in rendered and "live changed title" not in rendered
    assert not list((prepared.config.parent / "docs").rglob("*.bib"))


def test_captured_configuration_drives_preparation(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prodockit.portable import project

    home = portable_project.parent / "docs/index.md"
    home.write_text(home.read_text().replace("#home .unnumbered", "#home"))
    load = project.load_project_config

    def edit_after_initial_load(path):
        previous = load(path)
        portable_project.write_text(portable_project.read_text().replace(
            'numbering = "continuous"', 'numbering = "per-document"'
        ))
        return previous

    monkeypatch.setattr(project, "load_project_config", edit_after_initial_load)
    prepared = prepare(str(portable_project))
    assert read_manifest(prepared.manifest)["input_hashes"]
    assert (prepared.config.parent / ".inputs/config.toml").read_bytes() == portable_project.read_bytes()
    # Continuous numbering in the stale initial load would make this chapter 2.
    assert "1.1 Installation" in (prepared.config.parent / "docs/index.md").read_text()


@pytest.mark.parametrize("change", ["add", "remove", "capture", "config"])
def test_prepared_inventory_is_checked_before_zensical(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    from prodockit.portable import project

    prepared = prepare(str(portable_project))
    root = prepared.config.parent
    if change == "add":
        (root / "docs/extra.txt").write_text("untracked input")
    elif change == "remove":
        (root / "docs/assets/map.png").unlink()
    elif change == "capture":
        (root / ".inputs/docs/index.md").write_text("changed capture")
    else:
        prepared.config.write_text("changed config")
    monkeypatch.setattr(project.subprocess, "run", lambda *_a, **_k: pytest.fail("CLI was run"))
    with pytest.raises(PortableError, match="prepared input changed"):
        project._build(prepared)


@pytest.mark.parametrize("change", ["fingerprint", "generation", "schema", "paths", "pages", "map", "runtime"])
def test_invalid_manifest_is_rejected(portable_project: Path, change: str) -> None:
    from prodockit.portable.project import _validate_prepared

    prepared = prepare(str(portable_project))
    manifest = read_manifest(prepared.manifest)
    if change == "fingerprint":
        manifest["directory_urls"] = False
    elif change == "generation":
        manifest["generation"] = "another-generation"
    elif change == "schema":
        manifest["schema"] = 1
    elif change == "paths":
        manifest["captured_inputs"][str(portable_project)] = "../zensical.toml"
    elif change == "pages":
        manifest["pages"]["index.md"]["links"] = [None]
    elif change == "map":
        manifest["pages"]["index.md"]["source_map"].pop()
    else:
        manifest["toolchain"]["pandoc"] = ["invalid"]
    if change == "fingerprint":
        prepared.manifest.write_text(json.dumps(manifest))
    else:
        write_manifest(prepared.manifest, manifest)
    with pytest.raises(PortableError):
        _validate_prepared(prepared)


def test_changed_toolchain_is_rejected(portable_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from prodockit.portable import manifest
    from prodockit.portable.project import _validate_prepared

    prepared = prepare(str(portable_project))
    monkeypatch.setattr(manifest, "version", lambda _: "a different version")
    with pytest.raises(PortableError, match="toolchain changed"):
        _validate_prepared(prepared)


def test_separate_public_build_and_manifest_validation(portable_project: Path) -> None:
    from prodockit.portable.project import command

    prepared = prepare(str(portable_project))
    subprocess.run(
        command(prepared.config, "build", "--clean", "--strict"),
        cwd=prepared.config.parent, check=True,
    )
    result = CliRunner().invoke(main, ["-p", "validate", "--manifest", str(prepared.manifest)])
    assert result.exit_code == 0, result.output
    assert not (prepared.site / ".inputs").exists()
    assert not (prepared.site / ".pdk-build.json").exists()  # Separate public CLI has no receipt.


def test_site_receipt_must_match_generation(portable_project: Path) -> None:
    prepared = build(str(portable_project))
    receipt = prepared.site / ".pdk-build.json"
    contents = json.loads(receipt.read_text())
    assert contents["content_id"] == read_manifest(prepared.manifest)["content_id"]
    contents["content_id"] = "another-preparation"
    receipt.write_text(json.dumps(contents))
    with pytest.raises(PortableError, match="receipt does not match"):
        validate(prepared)


@pytest.mark.parametrize("change", ["missing-receipt", "wrong-project", "stale", "site-files"])
def test_portable_pdf_rejects_unverified_site(
    portable_project: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.portable import project

    built = build(str(portable_project))
    args = ["-p", "pdf", "--manifest", str(built.manifest)]
    if change == "missing-receipt":
        (built.site / ".pdk-build.json").unlink()
        message = "requires a completed pdk -p build"
    elif change == "wrong-project":
        other = portable_project.with_name("other.toml")
        other.write_bytes(portable_project.read_bytes())
        args += ["-f", str(other)]
        message = "different original configuration"
    elif change == "stale":
        (portable_project.parent / "docs/references.md").write_text("# Changed\n")
        message = "portable output is stale"
    else:
        (built.site / "assets/map.png").write_bytes(b"unexpected bytes")
        message = "site files changed after build"
    monkeypatch.setattr(
        project, "render_portable_pdf", lambda *a, **k: pytest.fail("unverified site reached PDF")
    )
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 1 and message in result.output, result.output
    assert not (built.manifest.parent / "pdf").exists()


def test_portable_pdf_preserves_published_pdf_if_sources_change(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.pdf import config

    built = build(str(portable_project))
    root = built.manifest.parent
    previous = root / "pdf" / "site_documentation.pdf"
    previous.parent.mkdir()
    previous.write_bytes(b"previous PDF")

    def render(_config, *, output_directory, **_kwargs):
        output = output_directory / previous.name
        output.write_bytes(b"replacement PDF")
        (portable_project.parent / "docs/references.md").write_text("# Changed\n")
        return str(output)

    monkeypatch.setattr(config, "build_pdf_from_built_site", render)
    result = CliRunner().invoke(main, ["-p", "pdf", "--manifest", str(built.manifest)])
    assert result.exit_code == 1 and "portable output is stale" in result.output, result.output
    assert previous.read_bytes() == b"previous PDF"
    assert not list(root.glob(".pdf-*"))


def test_ordinary_pdf_refuses_a_portable_site(portable_project: Path) -> None:
    from prodockit.pdf.site import BuiltSiteError, validate_built_site
    from prodockit.project_config import load_project_config

    built = build(str(portable_project))
    with pytest.raises(BuiltSiteError, match="portable site selected"):
        validate_built_site(load_project_config(built.config), ["index.md"])


@pytest.mark.skipif(
    not shutil.which("pandoc") or not shutil.which("weasyprint"),
    reason="requires real Pandoc and WeasyPrint",
)
def test_portable_pdf_uses_selected_site_and_matches_ordinary_pdf(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prodockit.pdf import config

    pymupdf = pytest.importorskip("pymupdf")
    root = portable_project.parent
    with (root / "docs/guide/install.md").open("a", encoding="utf-8") as guide:
        guide.write("\n[Project website](https://example.com/project)\n")
    monkeypatch.setattr(
        config, "_prepare_pdf_build_runtime", lambda *_a, **_k: (shutil.which("pandoc"), "")
    )
    runner = CliRunner()
    standard = runner.invoke(main, ["build", "--strict", "-f", str(portable_project)])
    assert standard.exit_code == 0, standard.output
    baseline = runner.invoke(main, ["pdf", "-f", str(portable_project)])
    assert baseline.exit_code == 0, baseline.output
    ordinary_pdf = root / "docs/site_documentation.pdf"
    expected = ordinary_pdf.read_bytes()
    portable = build(str(portable_project))
    # Never fall back to the ordinary HTML or overwrite its PDF.
    site = root / "site"
    (site / "index.html").write_text("ordinary site sentinel", encoding="utf-8")
    config_bytes = portable_project.read_bytes()
    result = runner.invoke(main, ["-p", "pdf", "--manifest", str(portable.manifest)])
    assert result.exit_code == 0, result.output
    rendered = portable.manifest.parent / "pdf/site_documentation.pdf"
    with (
        pymupdf.open(stream=expected, filetype="pdf") as a,
        pymupdf.open(rendered) as b,
    ):
        assert a.get_toc() == b.get_toc()
        assert [page.get_text() for page in a] == [page.get_text() for page in b]
        assert [page.rect for page in a] == [page.rect for page in b]
        assert any("1.1 Installation" in page.get_text() for page in b)
        assert any(
            link.get("uri") == "https://example.com/project"
            for page in b
            for link in page.get_links()
        )
    assert ordinary_pdf.read_bytes() == expected
    assert (site / "index.html").read_text() == "ordinary site sentinel"
    assert (portable.site / rendered.name).read_bytes() == expected
    assert portable_project.read_bytes() == config_bytes
    validate(portable, require_receipt=True)

    single = runner.invoke(
        main, ["--portable", "pdf", "--manifest", str(portable.manifest), "-m", "guide/install.md"]
    )
    assert single.exit_code == 0, single.output
    with pymupdf.open(portable.manifest.parent / "pdf/install.pdf") as document:
        text = "".join(page.get_text() for page in document)
        assert "Same page:" in text and "Unchanged table" not in text


@pytest.mark.parametrize("spacing", ["", "\n", "\n\n"])
def test_portable_hotspots_match_ordinary_block_boundaries(
    portable_project: Path, spacing: str,
) -> None:
    root = portable_project.parent
    with (root / "docs/guide/install.md").open("a", encoding="utf-8") as guide:
        guide.write(f"{spacing}Text after the hotspot block.\n")
    ordinary = CliRunner().invoke(main, ["build", "--clean", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    portable = build(str(portable_project))
    page = "guide/install/index.html"
    assert (root / "site" / page).read_bytes() == (portable.site / page).read_bytes()
    assert (root / "site/search.json").read_bytes() == (portable.site / "search.json").read_bytes()


def test_prepare_build_and_validate_without_private_context(
    portable_project: Path, disable_private_context: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = portable_project.parent
    runner = CliRunner()
    result = runner.invoke(main, ["build", "-f", str(portable_project), "--clean", "--strict"])
    assert result.exit_code == 0, result.output
    original = _article(root / "site/index.html").select_one("a.prodockit-ref")
    assert original is not None
    normal_path = os.environ["PYTHONPATH"]
    disable_private_context()

    def invoke(*args: str) -> str:
        result = subprocess.run(
            [sys.executable, "-m", "prodockit", "--portable", *args],
            cwd=root, capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    def manifest_from(output: str) -> Path:
        paths = [line.removeprefix("Manifest: ") for line in output.splitlines()
                 if line.startswith("Manifest: ")]
        assert len(paths) == 1, output
        return Path(paths[0])

    prepared = manifest_from(invoke("prepare", "-f", str(portable_project)))
    assert read_manifest(prepared)["mode"] == "portable"
    assert "1.1 Installation" in (prepared.parent / "docs/index.md").read_text(encoding="utf-8")
    manifest = manifest_from(invoke("build", "-f", str(portable_project)))
    assert "validated" in invoke("validate", "--manifest", str(manifest))
    site = manifest.parent / "site"
    portable = _article(site / "index.html")
    ref = portable.select_one("a.prodockit-ref")
    assert ref is not None
    assert (ref["href"], ref.get_text()) == (original["href"], original.get_text())
    assert portable.select_one("table") is not None
    assert (
        _article(site / "guide/install/index.html").select_one("figure.pdk-hotspots")
        is not None
    )
    assert json.loads((site / ".pdk-build.json").read_text())["mode"] == "portable"
    # Switching back never consumes the prepared tree, even if it is damaged.
    (manifest.parent / "docs/index.md").write_text("BROKEN PREPARED SOURCE")
    monkeypatch.setenv("PYTHONPATH", normal_path)
    result = runner.invoke(main, ["build", "-f", str(portable_project), "--clean", "--strict"])
    assert result.exit_code == 0, result.output
    assert (
        _article(root / "site/index.html").select_one("a.prodockit-ref").get_text()
        == "1.1 Installation"
    )


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="requires real Pandoc citeproc")
def test_bibliography_uses_citeproc_before_zensical_indexes(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a") as config:
        config.write(
            '\n[project.markdown_extensions."prodockit.bibliography"]\nbib_file = "references.bib"\n'
        )
    (root / "references.bib").write_text(
        "@book{example, title={A distinctive research title}, author={Doe, Jane}, year={2025}}\n"
    )
    with (root / "docs/index.md").open("a") as page:
        page.write("\nA citation: \\cite{example}.\n")
    with (root / "docs/references.md").open("a") as page:
        page.write("\n## Reference list\n\n\\bibliography\n")
    prepared = build(str(portable_project), pandoc=Path(shutil.which("pandoc")))
    soup = _article(prepared.site / "references/index.html")
    assert soup.find(id="ref-example") is not None
    assert soup.select_one('nav a[href="#reference-list"]') is not None
    link = _article(prepared.site / "index.html").select_one(".prodockit-bib-cite a")
    assert link["href"] == "references/#ref-example"
    assert (
        "a distinctive research title"
        in (prepared.config.parent / "docs/references.md").read_text().lower()
    )


@pytest.fixture
def bibliography_runtime(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, Path]:
    pandoc = shutil.which("pandoc")
    if pandoc is None:
        pytest.skip("requires real Pandoc citeproc")
    guard = portable_project.parent / "runtime"
    guard.mkdir()
    startup = guard / "sitecustomize.py"
    startup.write_text(
        "from pathlib import Path\n"
        "import prodockit.bibliography as bibliography\n"
        f"bibliography._project_pandoc_executable = lambda: Path({pandoc!r})\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(guard), os.environ["PYTHONPATH"])))
    return pandoc, startup


@pytest.mark.parametrize(("backlinks", "numbered"), [(True, False), (True, True), (False, False)])
def test_page_bibliographies_match_legacy_in_real_builds(
    portable_project: Path, bibliography_runtime: tuple[str, Path], backlinks: bool, numbered: bool
) -> None:
    pandoc, startup = bibliography_runtime
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as config:
        config.write(
            '\n[project.markdown_extensions.footnotes]\n'
            '[project.markdown_extensions."prodockit.bibliography"]\n'
            f'page_backlinks = {str(backlinks).lower()}\n'
            f'page_backlink_numbers = {str(numbered).lower()}\n'
        )
    (root / "references.bib").write_text(
        "@book{global, title={Global source}, author={Doe, Jane}, year={2025}}\n",
        encoding="utf-8",
    )
    alternate = root / "background.bib"
    alternate.write_text(
        "@book{local, title={Local source}, author={Roe, John}, year={2024}}\n"
        "@book{unused, title={Unused source}, author={Doe, Jane}, year={2023}}\n",
        encoding="utf-8",
    )
    guide = root / "docs/guide/install.md"
    guide.write_text(
        guide.read_text()
        + "\n\\pagebibliography{background.bib}{Sources & further reading}\n"
        "\nSee \\cite{local}, \\cite{global} and \\cite{local} again. Unknown \\cite{missing}.\n"
        "\n\\pagebibliography{ background.bib }{Duplicate title}\n"
        "\nLast authored paragraph.[^end]\n\n[^end]: A footnote.\n",
        encoding="utf-8",
    )
    index = root / "docs/index.md"
    index.write_text(
        index.read_text() + "\nSee \\cite{global}.\n\n\\pagebibliography{background.bib}\n",
        encoding="utf-8",
    )
    references = root / "docs/references.md"
    references.write_text(
        references.read_text() + "\nA citation to a local-only entry \\cite{local}.\n"
        "\n\\bibliography\n",
        encoding="utf-8",
    )
    originals = {path: path.read_bytes() for path in (guide, index, references, alternate)}

    result = CliRunner().invoke(
        main, ["build", "-f", str(portable_project), "--strict", "--clean"]
    )
    assert result.exit_code == 0, result.output

    def rendered(site: Path):
        soup = _article(site / "guide/install/index.html")
        title = soup.select_one("h2#sources-further-reading")
        assert title is not None and title.get_text(strip=True).startswith(
            "Sources & further reading"
        )
        assert soup.select_one('nav a[href="#sources-further-reading"]') is not None
        assert len(soup.select(".prodockit-page-bibliography")) == 1
        assert len(soup.select("#ref-local")) == 1 and soup.select_one("#ref-unused") is None
        assert soup.select_one("#ref-global") is None
        assert soup.select_one(".prodockit-bib-cite-unresolved").get_text() == "?"
        article = soup.select_one("article.md-content__inner")
        assert article.get_text().index("Last authored paragraph") < article.get_text().index(
            "Sources & further reading"
        ) < article.get_text().index("A footnote.")
        other_page = _article(site / "index.html")
        assert other_page.select_one(".prodockit-page-bibliography") is None
        assert other_page.select_one('.prodockit-bib-cite a')["href"] == "references/#ref-global"
        global_page = _article(site / "references/index.html")
        unlinked = global_page.select_one(".prodockit-bib-cite")
        assert unlinked is not None and "Roe 2024" in unlinked.get_text()
        assert unlinked.a is None
        assert global_page.select_one("#ref-local") is None
        citations = [
            (anchor.parent.get("id"), anchor["href"], anchor.get_text())
            for anchor in soup.select(".prodockit-bib-cite a")
        ]
        returns = [
            (anchor["href"], anchor.get_text(), anchor["aria-label"])
            for anchor in soup.select("#ref-local a.prodockit-bib-backlink")
        ]
        return citations, returns

    expected = rendered(root / "site")
    assert [href for _, href, _ in expected[0]] == [
        "#ref-local", "../../references/#ref-global", "#ref-local"
    ]
    assert len(expected[1]) == (2 if backlinks else 0)
    if backlinks:
        assert [href for href, _, _ in expected[1]] == [
            "#" + expected[0][0][0], "#" + expected[0][2][0]
        ]
        assert [label for _, label, _ in expected[1]] == (["↩1", "↩2"] if numbered else ["↩", "↩"])
    else:
        assert all(occurrence is None for occurrence, _, _ in expected[0])
    with startup.open("a", encoding="utf-8") as guard_file:
        guard_file.write(
            "def forbidden(*args, **kwargs):\n"
            "    raise AssertionError('legacy bibliography adaptor was called')\n"
            "bibliography.BibliographyExtension.extendMarkdown = forbidden\n"
        )
    prepared = build(str(portable_project), pandoc=Path(pandoc))
    assert rendered(prepared.site) == expected
    assert all(path.read_bytes() == data for path, data in originals.items())
    manifest = read_manifest(prepared.manifest)
    assert str(alternate) in manifest["captured_inputs"]
    if backlinks:
        built = prepared.site / "guide/install/index.html"
        rendered_html = _article(built)
        arrow = rendered_html.select_one("a.prodockit-bib-backlink")
        assert arrow is not None
        arrow.decompose()
        built.write_text(str(rendered_html), encoding="utf-8")
        with pytest.raises(PortableError, match=r"expected reference to guide/install.md#cite-"):
            validate(prepared)


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="requires real Pandoc citeproc")
def test_page_bibliography_uses_default_file_and_heading(portable_project: Path) -> None:
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions."prodockit.bibliography"]\n')
    root = portable_project.parent
    (root / "references.bib").write_text(
        "@book{example, title={Default source}, author={Doe, Jane}, year={2025}}\n",
        encoding="utf-8",
    )
    source = root / "docs/index.md"
    source.write_text(source.read_text() + "\n\\pagebibliography\n\nSee \\cite{example}.\n")
    pandoc = shutil.which("pandoc")
    assert pandoc
    prepared = build(str(portable_project), pandoc=Path(pandoc))
    soup = _article(prepared.site / "index.html")
    assert soup.select_one("h2#references") is not None
    assert soup.select_one(".prodockit-page-bibliography #ref-example") is not None
    link = soup.select_one(".prodockit-bib-cite a")
    assert link is not None and link["href"] == "#ref-example"
    # With an overlapping global list on the same page, the local citation
    # would otherwise link to whichever entry Zensical happens to emit first.
    with source.open("a", encoding="utf-8") as page:
        page.write("\n\\bibliography\n")
    with pytest.raises(PortableError, match=r"index\.md: duplicate bibliography entry anchor"):
        build(str(portable_project), pandoc=Path(pandoc))


def test_global_and_page_local_bibliography_match_in_both_build_modes(
    portable_project: Path, bibliography_runtime: tuple[str, Path],
) -> None:
    pandoc, _ = bibliography_runtime
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as config:
        config.write(
            '\n[project.markdown_extensions."prodockit.bibliography"]\n'
            'page_backlinks = true\npage_backlink_numbers = true\n'
        )
    (root / "references.bib").write_text(
        "@book{shared, title={Shared source}, author={Doe, Jane}, year={2025}}\n"
        "@book{project, title={Project source}, author={Roe, John}, year={2024}}\n"
        "@book{unused, title={Unused source}, author={Other, Jo}, year={2023}}\n",
        encoding="utf-8",
    )
    with (root / "docs/index.md").open("a", encoding="utf-8") as page:
        page.write("\nRead \\cite{shared}, \\cite{project}, and \\cite{shared} again.\n")
    with (root / "docs/guide/install.md").open("a", encoding="utf-8") as page:
        page.write(
            "\n\\pagebibliography{}{Guide references}\n"
            "\nStart with \\cite{shared}.\n\nLater, revisit \\cite{shared}.\n"
        )
    with (root / "docs/references.md").open("a", encoding="utf-8") as page:
        page.write("\n## Project references\n\n\\bibliography{}{true}\n")

    runner = CliRunner()
    result = runner.invoke(main, ["build", "--strict", "--clean", "-f", str(portable_project)])
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        main, ["--portable", "build", "--clean", "-f", str(portable_project), "--pandoc", pandoc]
    )
    assert result.exit_code == 0, result.output
    manifests = [
        Path(line.removeprefix("Manifest: ")) for line in result.output.splitlines()
        if line.startswith("Manifest: ")
    ]
    assert len(manifests) == 1, result.output
    portable_site = manifests[0].parent / "site"

    guide_bibliographies = []
    ordinary_site = root / "site"
    for site in (ordinary_site, portable_site):
        home = _article(site / "index.html")
        guide = _article(site / "guide/install/index.html")
        references = _article(site / "references/index.html")
        for soup, heading in ((guide, "guide-references"), (references, "project-references")):
            assert soup.select_one(f"h2#{heading}") is not None
            assert soup.select_one(f'nav.md-nav--secondary a[href="#{heading}"]') is not None

        assert {entry["id"] for entry in references.select(".csl-entry")} == {
            "ref-shared", "ref-project",
        }
        local_entries = guide.select(".prodockit-page-bibliography .csl-entry")
        assert [entry["id"] for entry in local_entries] == ["ref-shared"]
        assert [
            link["href"] for link in home.select(".prodockit-bib-cite a")
        ] == ["references/#ref-shared", "references/#ref-project", "references/#ref-shared"]
        assert not references.select("a.prodockit-bib-backlink")

        occurrences = guide.select(".prodockit-bib-cite")
        assert len(occurrences) == 2
        assert [citation.a["href"] for citation in occurrences] == ["#ref-shared", "#ref-shared"]
        ids = [citation["id"] for citation in occurrences]
        assert len(set(ids)) == 2
        backlinks = local_entries[0].select("a.prodockit-bib-backlink")
        assert [link["href"] for link in backlinks] == [f"#{occurrence}" for occurrence in ids]
        assert [link.get_text() for link in backlinks] == ["↩1", "↩2"]

        # Portable emits the heading before the section so Zensical can index it.
        # Compare rendered heading, contents, entries and citations independently.
        guide_bibliographies.append((
            guide.select_one("h2#guide-references"),
            guide.select('nav.md-nav--secondary a[href="#guide-references"]'),
            local_entries,
            occurrences,
        ))

    assert guide_bibliographies[0] == guide_bibliographies[1]
    for page in ("index.html", "references/index.html"):
        assert (portable_site / page).read_bytes() == (ordinary_site / page).read_bytes(), page


def test_default_wrapper_selects_nonstandard_configuration(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = portable_project.parent
    config = portable_project.rename(root / "custom.toml")
    source = root / "docs/index.md"
    source.write_text(source.read_text().replace("#home .unnumbered", "#home"))
    # An inherited override must not defeat the explicit per-invocation choice.
    monkeypatch.setenv("PRODOCKIT_CONFIG_FILE", str(root / "missing.toml"))
    result = CliRunner().invoke(main, ["build", "-f", str(config), "--strict"])
    assert result.exit_code == 0, result.output
    assert (
        _article(root / "site/index.html").select_one("a.prodockit-ref").get_text()
        == "2.1 Installation"
    )
    assert os.environ["PRODOCKIT_CONFIG_FILE"] == str(root / "missing.toml")


@pytest.mark.parametrize("numbering", ["continuous", "per-document"])
@pytest.mark.parametrize("directory_urls", [True, False])
def test_shared_semantics_match_across_build_modes(
    portable_project: Path, numbering: str, directory_urls: bool,
) -> None:
    root = portable_project.parent
    config = portable_project.read_text().replace(
        'site_name = "Portable prototype"',
        f'site_name = "Portable prototype"\nuse_directory_urls = {str(directory_urls).lower()}',
    ).replace('numbering = "continuous"', f'numbering = "{numbering}"\nappendix_attr = "annex"')
    portable_project.write_text(config)
    (root / "docs/index.md").write_text(r"""# Cover {: #cover .unnumbered }

# First {: #first }

Forward: \ref{second}, \autoref{detail}, \ref{cafe-tea}, \ref{overview_1}, \ref{note}.

Appendix: \ref{terms}. Back to cover: \ref{cover}.
""")
    (root / "docs/guide/install.md").write_text("""# Second {: #second }

### Detail

## Café & *tea*

## Overview

## Overview

## Note {: .unnumbered }
""")
    (root / "docs/references.md").write_text("""---
annex: true
---
# Appendix

## Terms
""")
    # A page outside navigation keeps per-document numbering even when its
    # front matter carries the appendix flag, matching the legacy approach.
    (root / "docs/loose.md").write_text("""---
annex: true
---
# Loose

Self: \\ref{loose}.
""")
    originals = {
        path: path.read_bytes()
        for path in [portable_project, *(root / "docs").rglob("*")]
        if path.is_file()
    }

    def references(site: Path) -> dict[str, list[tuple[str, str]]]:
        result = {}
        for page in site.rglob("*.html"):
            result[page.relative_to(site).as_posix()] = [
                (link.get_text(), str(link["href"]))
                for link in _article(page).select("a.prodockit-ref, a.prodockit-autoref")
            ]
        return result

    runner = CliRunner()
    normal = runner.invoke(main, ["build", "-f", str(portable_project), "--clean", "--strict"])
    assert normal.exit_code == 0, normal.output
    before = references(root / "site")
    chapter = "2" if numbering == "continuous" else "1"
    appendix = "A" if numbering == "continuous" else "1"
    assert [text for text, href in before["index.html"]] == [
        f"{chapter} Second", f"{chapter}.1.1 Detail", f"{chapter}.2 Café & tea",
        f"{chapter}.4 Overview", "Note", f"{appendix}.1 Terms", "Cover",
    ]
    prepared = build(str(portable_project))
    assert references(prepared.site) == before
    assert references(root / "site") == before
    manifest = json.loads(prepared.manifest.read_text())
    assert manifest["pages"]["loose.md"]["numbering"] == {
        "start_count": 0, "appendix_letter": None,
    }
    normal = runner.invoke(main, ["build", "-f", str(portable_project), "--clean", "--strict"])
    assert normal.exit_code == 0, normal.output
    assert references(root / "site") == before
    assert all(path.read_bytes() == contents for path, contents in originals.items())


@pytest.mark.parametrize("directory_urls", [True, False], ids=["directory-urls", "flat-urls"])
def test_unlisted_page_is_published_and_searchable_in_both_modes(
    portable_project: Path, directory_urls: bool,
) -> None:
    root = portable_project.parent
    config = portable_project.read_text(encoding="utf-8").replace(
        "[project]", f"[project]\nuse_directory_urls = {str(directory_urls).lower()}", 1
    )
    portable_project.write_text(config, encoding="utf-8")
    home = root / "docs/index.md"
    home.write_text(
        home.read_text(encoding="utf-8").replace("#home .unnumbered", "#home")
        + "\n[Read background](notes/background.md#background-check)\n",
        encoding="utf-8",
    )
    unlisted = root / "docs/notes/background.md"
    unlisted.parent.mkdir()
    unlisted.write_text(
        r"""---
is_appendix: true
---
# Background note

## Background check

Self: \ref{background-check}. In navigation: \ref{installation}.
""",
        encoding="utf-8",
    )

    ordinary = CliRunner().invoke(
        main, ["build", "--clean", "--strict", "-f", str(portable_project)]
    )
    assert ordinary.exit_code == 0, ordinary.output
    portable = build(str(portable_project))
    route = "notes/background/" if directory_urls else "notes/background.html"
    output = "notes/background/index.html" if directory_urls else route
    guide = "../../guide/install/" if directory_urls else "../guide/install.html"
    destination = route + "#background-check"
    for site in (root / "site", portable.site):
        homepage = _article(site / "index.html")
        assert homepage.select_one(f'article a[href="{destination}"]').get_text() == (
            "Read background"
        )
        assert not homepage.select_one(f'nav.md-nav--primary a[href="{route}"]')

        page = _article(site / output)
        assert page.select_one("article h2#background-check") is not None
        assert [(link["href"], link.get_text()) for link in page.select("a.prodockit-ref")] == [
            ("#background-check", "1.1 Background check"),
            (guide + "#installation", "2.1 Installation"),
        ]
        search = json.loads((site / "search.json").read_bytes())
        assert any(
            item["location"] == destination and item["title"] == "Background check"
            for item in search["items"]
        )

    assert (portable.site / output).read_bytes() == (root / "site" / output).read_bytes()
    assert read_manifest(portable.manifest)["pages"]["notes/background.md"]["numbering"] == {
        "start_count": 0, "appendix_letter": None,
    }


@pytest.mark.parametrize("setting", ["draft_docs", "exclude_docs", "not_in_nav"])
def test_portable_refuses_configured_page_filters(portable_project: Path, setting: str) -> None:
    config = portable_project.read_text(encoding="utf-8").replace(
        "[project]", f'[project]\n{setting} = "guide/install.md"', 1
    )
    portable_project.write_text(config, encoding="utf-8")
    result = CliRunner().invoke(main, ["-p", "prepare", "-f", str(portable_project)])
    assert result.exit_code != 0
    assert f"{setting} is outside the feasibility prototype; use the existing mode" in result.output


@pytest.mark.parametrize("prefix", [["--portable"], ["-p"]])
def test_cli_aliases_and_opt_in(portable_project: Path, prefix: list[str]) -> None:
    result = CliRunner().invoke(main, [*prefix, "prepare", "-f", str(portable_project)])
    assert result.exit_code == 0, result.output
    assert "Prepared configuration:" in result.output
    assert CliRunner().invoke(main, ["prepare", "-f", str(portable_project)]).exit_code == 2
    assert CliRunner().invoke(main, [*prefix, "pdf"]).exit_code == 2


def test_project_default_publishes_site_and_pdf(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = portable_project.parent
    monkeypatch.chdir(project)
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.extra]\npdk_build_mode = "portable"\n')
    monkeypatch.setattr("prodockit.cli.check_pdf_environment", lambda _: None)

    def render(_config, *, output_directory, **_):
        output = output_directory / "site_documentation.pdf"
        output.write_bytes(b"%PDF-1.7")
        return str(output)

    monkeypatch.setattr("prodockit.pdf.config.build_pdf_from_built_site", render)
    runner = CliRunner()
    site = project / "site"
    receipt = site / ".pdk-build.json"
    missing = runner.invoke(main, ["pdf"])
    assert "run pdk build" in missing.output
    result = runner.invoke(main, ["build", "--clean", "--strict"])
    assert result.exit_code == 0, result.output
    assert receipt.is_file()
    first_receipt = receipt.read_bytes()
    explicit = runner.invoke(main, ["-p", "build"])
    assert explicit.exit_code == 0, explicit.output
    assert receipt.read_bytes() == first_receipt
    for _ in range(2):
        result = runner.invoke(main, ["pdf"])
        assert result.exit_code == 0, result.output
        assert (site / "site_documentation.pdf").read_bytes() == b"%PDF-1.7"
        assert not (project / "docs/site_documentation.pdf").exists()
    with (project / "docs/index.md").open("a", encoding="utf-8") as source:
        source.write("\nNew prose.\n")
    stale = runner.invoke(main, ["pdf"])
    assert stale.exit_code != 0
    assert "stale" in stale.output
    ordinary = runner.invoke(main, ["--ordinary", "build", "--clean", "--strict"])
    assert ordinary.exit_code == 0, ordinary.output
    assert not receipt.exists()


@pytest.mark.parametrize(
    "text",
    [
        "- A nested \\cite{target}.\n",
        "# Title\n\n{{ generated_heading() }}\n",
        '# Title\n\n--8<-- "snippet.md"\n',
        "# Title\n\n- Nested \\pagebibliography\n",
        "# Title\n\n- Nested \\citeref{key}\n",
        "Setext\n======\n",
        "# Title\n\n!!! note\n    \\ref{target}\n",
    ],
)
def test_refuses_unproved_constructs(text: str) -> None:
    with pytest.raises(PortableError):
        scan("guide/page.md", text)




_CONTAINER_EXTENSIONS = {
    "admonition", "pymdownx.details", "pymdownx.tabbed",
    "pymdownx.superfences", "prodockit.glossary", "prodockit.citations",
}



def test_literal_html_blocks_render_identically(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as config:
        config.write(
            "\n[project.markdown_extensions.admonition]\n"
            "[project.markdown_extensions.md_in_html]\n"
        )
    guide = root / "docs/guide/install.md"
    literal = r"""
!!! note "Restart message"

    <pre style="white-space: pre-wrap;">========================
    RESTART YOUR TERMINAL
    ========================
    <code>Literal &lt;example&gt;</code>
    </pre>

<div class="literal-example">
<code>
=== "Literal"
////
data-term="literal"
</code>
</div>

Read \ref{installation} after the examples.
"""
    authored = guide.read_bytes() + literal.encode("utf-8")
    guide.write_bytes(authored)
    ordinary = CliRunner().invoke(main, ["build", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    original = _article(root / "site/guide/install/index.html")
    portable = _article(prepared.site / "guide/install/index.html")
    assert original.select(".admonition pre, .literal-example") == portable.select(
        ".admonition pre, .literal-example"
    )
    assert "Literal <example>" in portable.select_one(".admonition pre").get_text()
    assert '=== "Literal"' in portable.select_one(".literal-example").get_text()
    assert portable.select(".prodockit-ref") == original.select(".prodockit-ref")
    assert guide.read_bytes() == authored
    validate(prepared, require_receipt=True)


@pytest.mark.parametrize("html", [
    "<pre>\\ref{inside}</pre>\\ref{outside}",
    "<pre>\\ref{inside}</pre>",
    "<pre>\\ref{unclosed}",
    "<div>\n<code>\\ref{inside}</code>\n\\ref{outside}\n</div>",
    '<div markdown="1">\n<pre>\\ref{ambiguous}</pre>\n</div>',
    '<pre data-term="active">\\ref{inside}</pre>',
    "<hr>\n<code>\\ref{not-in-block}</code>",
])
def test_literal_html_keeps_affected_syntax_checks(html: str) -> None:
    with pytest.raises(PortableError, match=r"index\.md:3: affected syntax in HTML"):
        scan("index.md", f"# Home\n\n{html}\n", extensions={"prodockit.glossary"})



def test_portable_tree_blocks_preserve_the_native_renderer(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as file:
        file.write(
            '\n[project.markdown_extensions."prodockit.tree"]\n'
            '[project.markdown_extensions."prodockit.steps"]\n'
            '[project.markdown_extensions.pymdownx.tabbed]\nalternate_style = true\n'
        )
    source = root / "docs/guide/install.md"
    example = r"""
/// tree
    attrs: {id: example-tree}
    indent: 4

docs/ - The documentation
    pages/
        index.md - **Home**; see \cite{} for the citation syntax
///

=== "Result"

    /// tree
    src/
      main.py
    ///

/// steps

//// step | Check files

/// tree
assets/
  map.png
///

////

///

```markdown
/// tree
example/
///
```

## After the trees

See \ref{installation}.
"""
    with source.open("a", encoding="utf-8") as file:
        file.write(example)
    authored = source.read_bytes()
    runner = CliRunner()
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    page = "guide/install/index.html"
    expected = _article(root / "site" / page)
    actual = _article(prepared.site / page)
    trees = actual.select(".prodockit-tree")
    assert len(trees) == 3
    assert trees == expected.select(".prodockit-tree")
    assert trees[0]["id"] == "example-tree"
    assert trees[0].select_one("li li li .tree-name").get_text() == "index.md"
    assert r"\cite{}" in trees[0].select_one("li li li .tree-note").get_text()
    assert actual.select_one(".tabbed-set .prodockit-tree") == trees[1]
    assert actual.select_one(".prodockit-steps .prodockit-tree") == trees[2]
    assert any("/// tree" in block.get_text() for block in actual.select("pre"))
    assert actual.select_one("h2#after-the-trees") is not None
    assert actual.select(".prodockit-ref") == expected.select(".prodockit-ref")
    assert source.read_bytes() == authored
    validate(prepared, require_receipt=True)


@pytest.mark.parametrize(("body", "line", "message"), [
    ("/// tree\ndocs/\n", 3, "unclosed tree block"),
    ("/// tree\ndocs/ - \\ref{target}\n///\n", 4, "affected syntax in tree content"),
    ("/// tree\n    indent: 0\n\ndocs/\n///", 3, "invalid tree options"),
    ("/// tree\n    attrs: {data-term: Example}\n\ndocs/\n///", 3,
     "affected syntax in tree attributes"),
    ("/// steps\n//// step\n//// tree\ndocs/\n////\n////\n///", 5,
     "different fence from its step"),
])
def test_portable_tree_boundaries_and_diagnostics(body: str, line: int, message: str) -> None:
    with pytest.raises(PortableError, match=rf"index\.md:{line}: .*{message}"):
        scan("index.md", f"# Home\n\n{body}\n", extensions={"prodockit.steps", "prodockit.tree"})



def test_admonition_references_and_caption_render_in_both_modes(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as file:
        file.write("""
[project.markdown_extensions.admonition]
[project.markdown_extensions."pymdownx.blocks.caption"]
types = [{name = "table-caption", prefix = "{}.", classes = "prodockit-table-caption"}]
""")
    guide = root / "docs/guide/install.md"
    authored = r"""# Guide

## Installation

!!! note "Results"

    Start with the recorded values.
    See \ref{results} and \autoref{home} for context.

    | Name | Value |
    | --- | --- |
    | Reading | 12 |
    /// table-caption | <
        attrs: {id: results}

    Results table
    ///

See \ref{results} again.
""".replace("\n", "\r\n")
    guide.write_bytes(authored.encode("utf-8"))
    runner = CliRunner()
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    expected, actual = (
        _article(site / "guide/install/index.html") for site in (root / "site", prepared.site)
    )
    selector = ".admonition :is(.prodockit-ref, .prodockit-autoref)"
    assert actual.select(selector) == expected.select(selector)
    assert [link.get_text() for link in actual.select(selector)] == ["Table 1.1", "Home"]
    assert actual.select_one(".admonition #results figcaption") == (
        expected.select_one(".admonition #results figcaption")
    )
    assert actual.select_one(".admonition #results table") is not None
    assert actual.select_one("#results").find(recursive=False).name == "figcaption"
    assert actual.select("article > p .prodockit-ref") == expected.select("article > p .prodockit-ref")
    details = read_manifest(prepared.manifest)["pages"]["guide/install.md"]
    spans = [span for span in details["source_map"] if span["kind"] in {"ref", "autoref"}]
    assert [
        authored[span["source_start"]["offset"]:span["source_end"]["offset"]] for span in spans
    ] == [r"\ref{results}", r"\autoref{home}", r"\ref{results}"]
    validate(prepared, require_receipt=True)
    assert guide.read_bytes() == authored.encode("utf-8")



def test_tab_references_and_captions_match_both_build_modes(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as file:
        file.write("""
[project.markdown_extensions.pymdownx.tabbed]
[project.markdown_extensions."pymdownx.blocks.caption"]
types = [
  { name = "figure-caption", prefix = "{}.", classes = "prodockit-figure-caption" },
  { name = "table-caption", prefix = "{}.", classes = "prodockit-table-caption" },
]
""")
    guide = root / "docs/guide/install.md"
    authored = r"""# Guide

## Installation

| Before |
| --- |
| Baseline |
/// table-caption | #before-tab
Table before the tabs.
///

=== "Markdown"

    ```markdown
    \ref{literal}
    /// table-caption | #literal
    A literal example.
    ///
    ```

=== "Result"

    Read the values
    in \ref{tab-table} and see \autoref{tab-figure}.

    | Name | Value |
    | --- | --- |
    | Reading | 12 |
    /// table-caption | <
        attrs: {id: tab-table}

    Results table.
    ///

    ![Map](../assets/map.png)
    /// figure-caption | #tab-figure
    Location map.
    ///

    1. Inspect the output.

        ![Screenshot](../assets/map.png){ width="40%" }
        /// figure-caption
            attrs: {id: tab-list-figure}

        Screenshot in a numbered item.
        ///

    2. Finish the procedure.

See \ref{tab-table} and \ref{tab-list-figure} outside the tabs.

| After |
| --- |
| Follow-up |
/// table-caption | #after-tab
Table after the tabs.
///
""".replace("\n", "\r\n")
    guide.write_bytes(authored.encode("utf-8"))
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = CliRunner().invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    expected, actual = (
        _article(site / "guide/install/index.html") for site in (root / "site", prepared.site)
    )
    selector = "article :is(.prodockit-ref, .prodockit-autoref)"
    assert actual.select(selector) == expected.select(selector)
    assert [(link["href"], link.get_text()) for link in actual.select(selector)] == [
        ("#tab-table", "Table 1.2"), ("#tab-figure", "Figure 1.1"), ("#tab-table", "Table 1.2"),
        ("#tab-list-figure", "Figure 1.2"),
    ]
    assert actual.select_one(".tabbed-set #tab-table").find(recursive=False).name == "figcaption"
    assert actual.select_one(".tabbed-set #tab-table table") == expected.select_one("#tab-table table")
    assert actual.select_one(".tabbed-set #tab-figure img") == expected.select_one("#tab-figure img")
    nested = actual.select_one(".tabbed-set figure#tab-list-figure")
    assert nested.find_parent("ol") is not None
    assert nested.select_one("img") == expected.select_one("#tab-list-figure img")
    assert nested.get("style") == expected.select_one("#tab-list-figure").get("style")
    assert [
        prefix.get_text(strip=True) for prefix in expected.select("figcaption .caption-prefix")
    ] == ["1.", "2.", "1.", "2.", "3."]
    assert actual.select("article figure") == expected.select("article figure")
    assert r"\ref{literal}" in actual.select_one(".tabbed-set pre").get_text()
    assert actual.select_one("#literal") is None
    source_map = read_manifest(prepared.manifest)["pages"]["guide/install.md"]["source_map"]
    assert [
        authored[span["source_start"]["offset"]:span["source_end"]["offset"]]
        for span in source_map if span["kind"] in {"ref", "autoref"}
    ] == [
        r"\ref{tab-table}", r"\autoref{tab-figure}", r"\ref{tab-table}", r"\ref{tab-list-figure}",
    ]
    validate(prepared, require_receipt=True)
    assert guide.read_bytes() == authored.encode("utf-8")


def test_wrapped_list_references_match_both_build_modes(portable_project: Path) -> None:
    root = portable_project.parent
    guide = root / "docs/guide/install.md"
    authored = r"""# Guide

## Installation

- Read the installation section
  and then see \ref{home}.

    See \autoref{installation} in a separate paragraph.

    1. A nested item mentions \ref{installation}
       and \autoref{home}.

- A literal example: `\ref{not-a-target}`.

After the list, see \ref{home}.
""".replace("\n", "\r\n")
    guide.write_bytes(authored.encode("utf-8"))
    runner = CliRunner()
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    expected, actual = (
        _article(site / "guide/install/index.html") for site in (root / "site", prepared.site)
    )
    selector = "article > ul"
    assert actual.select_one(selector) == expected.select_one(selector)
    assert [
        link.get_text() for link in actual.select(f"{selector} :is(.prodockit-ref, .prodockit-autoref)")
    ] == ["Home", "1.1 Installation", "1.1 Installation", "Home"]
    assert actual.select_one("article ul ol li") is not None
    assert actual.select_one(f"{selector} code").get_text() == r"\ref{not-a-target}"
    details = read_manifest(prepared.manifest)["pages"]["guide/install.md"]
    spans = [span for span in details["source_map"] if span["kind"] in {"ref", "autoref"}]
    assert [
        authored[span["source_start"]["offset"]:span["source_end"]["offset"]] for span in spans
    ] == [r"\ref{home}", r"\autoref{installation}", r"\ref{installation}", r"\autoref{home}",
          r"\ref{home}"]
    validate(prepared, require_receipt=True)
    assert guide.read_bytes() == authored.encode("utf-8")


@pytest.mark.parametrize(("text", "message"), [
    ("1) See \\ref{target}.", "cannot map the list marker"),
    ("- [See \\ref{target}](https://example.test).", "references inside links"),
    ("- A citation \\cite{target}.", "affected syntax in nested content"),
])
def test_list_reference_scope(text: str, message: str) -> None:
    with pytest.raises(PortableError, match=rf"index\.md:3: .*{message}"):
        scan("index.md", f"# Home\n\n{text}\n")


def test_native_containers_render_the_same_in_both_modes(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as file:
        file.write(
            '\n[project.markdown_extensions.admonition]\n'
            '[project.markdown_extensions.pymdownx.details]\n'
            '[project.markdown_extensions.pymdownx.tabbed]\nalternate_style = true\n'
        )
    source = root / "docs/guide/install.md"
    containers = r"""
!!! warning "Native warning"

    Ordinary **formatted content** and a [link](../index.md#home).

    ???+ tip "Read more"

        A nested paragraph.

=== "macOS"

    !!! note "Literal examples"

        ```markdown
        ## Literal heading
        \ref{literal-reference}
        ```

=== "Ubuntu"

    Prose with an inline `\ref{literal-reference}` example.

## After containers

See \ref{installation}.
"""
    with source.open("a", encoding="utf-8") as page:
        page.write(containers)
    originals = {path: path.read_bytes() for path in (portable_project, source)}
    runner = CliRunner()
    args = ["build", "--strict", "--clean", "-f", str(portable_project)]
    normal = runner.invoke(main, args)
    assert normal.exit_code == 0, normal.output
    prepared = build(str(portable_project))
    generated = (prepared.config.parent / "docs/guide/install.md").read_text(encoding="utf-8")
    native = containers.split("\n## After containers", maxsplit=1)[0]
    assert native in generated
    expected = _article(root / "site/guide/install/index.html")
    rendered = _article(prepared.site / "guide/install/index.html")
    for selector in ("article > .admonition", "article > .tabbed-set"):
        ordinary_container = expected.select_one(selector)
        portable_container = rendered.select_one(selector)
        assert ordinary_container is not None and portable_container == ordinary_container
    assert rendered.select_one("details[open] summary").get_text(strip=True) == "Read more"
    assert "\\ref{literal-reference}" in rendered.select_one(".tabbed-set pre").get_text()
    assert [heading["id"] for heading in rendered.select("article h2")] == [
        "installation", "after-containers",
    ]
    validate(prepared, require_receipt=True)
    assert all(path.read_bytes() == data for path, data in originals.items())
    switched = runner.invoke(main, args)
    assert switched.exit_code == 0, switched.output
    assert _article(root / "site/guide/install/index.html").select_one("article") == (
        expected.select_one("article")
    )


@pytest.mark.parametrize(
    ("body", "line", "message"),
    [
        ("??? note\n\n    See \\ref{topic}.", 5, "nested content"),
        ('!!! note "See \\ref{topic}"\n\n    Text.', 3, "nested content"),
        ('=== "Tab"\n\n    !!! note\n\n        \\pagebibliography', 7, "nested content"),
        ('???+ note "Summary"\n\n    ## New heading', 5, "top-level ATX"),
        ('??? note "# Summary"\n\n    Text.', 3, "headings in collapsible titles"),
        ('=== "Tab"\n\n    Entry\n    {: data-term="Term" }', 6, "direct tab paragraph"),
        ('=== "Tab"\n\n    - See \\gls{term}.', 5, "nested content"),
        ('=== "Tab"\n\n    See [\\gls{term}](https://example.test).', 5,
         "references inside links"),
        ('=== "Tab"\n\n    Entry\n    {: data-cite-text="Author" }', 6,
         "direct tab paragraph"),
        ('=== "Tab"\n\n    - See \\citeref{target}.', 5, "nested content"),
        ('=== "Tab"\n\n    See \\citeref{target} and \\cite{term}.', 5, "nested content"),
        ('=== "Tab"\n\n    See [\\citeref{target}](https://example.test).', 5,
         "references inside links"),
        ('!!! note\n\n    ```image-hotspots\n    image: map.svg\n    ```', 5, "nested hotspots"),
        ('!!! note\n\n    ```markdown\n    \\ref{topic}', 5, "aligned, closed SuperFences"),
        ('!!! note\n\n    ```markdown\n    \\ref{topic}\n     ```', 5,
         "aligned, closed SuperFences"),
        ('!!! note\n\n        \\ref{topic}', 5, "use a closed fence"),
        ('??? note\n\n    ![Map](map.svg)\n    /// figure-caption\n    Map\n    ///', 6,
         "numbered captions in native containers"),
        ('!!! note\n\n    <div markdown="1">\n    ## Generated heading\n    </div>', 5,
         "affected syntax in HTML"),
    ],
)
def test_native_containers_report_affected_syntax(body: str, line: int, message: str) -> None:
    with pytest.raises(PortableError, match=rf"index\.md:{line}: .*{message}"):
        scan("index.md", f"# Home\n\n{body}\n", extensions=_CONTAINER_EXTENSIONS)




def test_numbered_list_tabs_and_admonitions_match_both_modes(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as file:
        file.write(
            '\n[project.markdown_extensions."prodockit.steps"]\n'
            '[project.markdown_extensions.admonition]\n'
            '[project.markdown_extensions.pymdownx.tabbed]\nalternate_style = true\n'
        )
    guide = root / "docs/guide/install.md"
    authored = r"""# Guide

## Installation

/// steps

//// step | Install Git

1. Choose an installation method.

    === "macOS"

        See \ref{home}.

        ```bash
        brew install git
        # \ref{literal}
        ```

    === "Windows"

        ```powershell
        winget install Git.Git
        ```

    !!! note "Check the setup"
        The installed tools should match
        the version in \autoref{installation}.

2. Verify the installed version.

////

///
""".replace("\n", "\r\n")
    guide.write_bytes(authored.encode("utf-8"))
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = CliRunner().invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    expected, actual = (
        _article(site / "guide/install/index.html") for site in (root / "site", prepared.site)
    )
    selector = ".prodockit-steps > li > ol"
    expected_list = expected.select_one(selector)
    actual_list = actual.select_one(selector)
    assert actual_list is not None and actual_list == expected_list
    first, second = actual_list.find_all("li", recursive=False)
    tabs = actual_list.select_one(".tabbed-set")
    assert tabs.find_previous_sibling("li") == first
    assert tabs.find_next_sibling("li") == second
    assert [label.get_text() for label in tabs.select(".tabbed-labels label")] == ["macOS", "Windows"]
    assert tabs.select_one("a.prodockit-ref")["href"] == "../../#home"
    assert r"\ref{literal}" in tabs.select_one("pre").get_text()
    note = actual_list.select_one(".admonition.note")
    assert note.select_one(".admonition-title").get_text() == "Check the setup"
    assert note.select_one("a.prodockit-autoref")["href"] == "#installation"
    assert second.get_text(strip=True) == "Verify the installed version."
    spans = read_manifest(prepared.manifest)["pages"]["guide/install.md"]["source_map"]
    assert [
        authored[item["source_start"]["offset"]:item["source_end"]["offset"]]
        for item in spans if item["kind"] in {"ref", "autoref"}
    ] == [r"\ref{home}", r"\autoref{installation}"]
    validate(prepared, require_receipt=True)
    assert guide.read_bytes() == authored.encode("utf-8")


@pytest.mark.parametrize("opening", ['=== "macOS"', '!!! note "macOS"'])
@pytest.mark.parametrize(("marker", "indent"), [("1.", "   "), ("1)", "    "), ("-", "    ")])
def test_portable_list_blocks_require_native_numbering_and_indentation(
    marker: str, indent: str, opening: str,
) -> None:
    source = f'{marker} Install Git.\n\n{indent}{opening}\n\n{indent}    Use Homebrew.\n'
    with pytest.raises(PortableError, match=r"index\.md:3: unsupported syntax"):
        scan("index.md", source, extensions=_CONTAINER_EXTENSIONS)


def test_steps_render_identically_after_portable_preparation(portable_project: Path) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as file:
        file.write(
            '\n[project.markdown_extensions."prodockit.steps"]\n'
            '[project.markdown_extensions.admonition]\n'
            '[project.markdown_extensions.md_in_html]\n'
            '[project.markdown_extensions.pymdownx.tabbed]\nalternate_style = true\n'
        )
    source = root / "docs/guide/install.md"
    procedure = r"""
[Jump to the first step](#first-step) or [the next one](#next-step).

/// steps
    start: 9
    attrs: {id: procedure, style: 'font-size: 1.2em'}

<span id="first-step"></span>

//// step | Check **the environment**
    attrs: {id: check}

!!! note "Platforms"

    Confirm the environment first.

<div id="platforms" markdown="1" class="platform-options">

=== "macOS"

    A [normal link](../index.md#home).

=== "Example"

    ```markdown title='Literal step example'
    //// step | Literal step
    \ref{literal}
    </div>
    ////
    ```

</div>

////

<a id='next-step'></a>

//// step
Continue with the next step.

```python title="An image-hotspots example.py"
print(r"\ref{also-literal}")
```

////

///

=== "Nested procedure"

    /// steps

    //// step | Check the result
    This is a separate procedure.
    ////

    ///

## After the procedure

See \ref{installation}.
"""
    with source.open("a", encoding="utf-8") as page:
        page.write(procedure)
    originals = {path: path.read_bytes() for path in (portable_project, source)}
    runner = CliRunner()
    args = ["build", "--strict", "--clean", "-f", str(portable_project)]
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    standard_page = root / "site/guide/install/index.html"
    expected = _article(standard_page)
    prepared = build(str(portable_project))
    generated = (prepared.config.parent / "docs/guide/install.md").read_text(encoding="utf-8")
    assert procedure.split("\n## After the procedure", maxsplit=1)[0] in generated
    actual = _article(prepared.site / "guide/install/index.html")
    wanted = expected.select("ol.prodockit-steps")
    assert len(wanted) == 2
    assert actual.select("ol.prodockit-steps") == wanted
    for article in (expected, actual):
        for anchor_id in ("first-step", "next-step"):
            assert article.select_one(f'#{anchor_id}').get_text(strip=True) == ""
            assert article.select_one(f'a[href="#{anchor_id}"]') is not None
    assert wanted[0]["start"] == "9"
    assert wanted[0]["style"] == "counter-reset: list-item 8; font-size: 1.2em"
    assert wanted[0].select_one("#check strong").get_text() == "the environment"
    wrapper = actual.select_one("ol.prodockit-steps #platforms.platform-options")
    assert wrapper.select_one(".tabbed-set") is not None
    assert [label.get_text() for label in wrapper.select(".tabbed-labels label")] == [
        "macOS", "Example",
    ]
    assert wrapper.select_one("a")["href"] == "../../#home"
    assert r"\ref{literal}" in wrapper.select_one("pre").get_text()
    assert "</div>" in wrapper.select_one("pre").get_text()
    assert [title.get_text() for title in actual.select("ol.prodockit-steps .filename")] == [
        "Literal step example", "An image-hotspots example.py",
    ]
    assert r"\ref{also-literal}" in actual.select("ol.prodockit-steps pre")[1].get_text()
    assert actual.select_one("h2#after-the-procedure") is not None
    validate(prepared, require_receipt=True)
    assert all(path.read_bytes() == data for path, data in originals.items())
    switched = runner.invoke(main, args)
    assert switched.exit_code == 0, switched.output
    assert _article(standard_page).select("ol.prodockit-steps") == wanted


@pytest.mark.parametrize(("body", "extensions", "line", "message"), [
    (
        '<div markdown="1">\n\n=== "Platform"\n\n    Native tabs.\n\n</div>',
        set(), 6, "affected syntax in HTML",
    ),
    (
        '<div markdown="1">\n\n=== "Platform"\n\n    Native tabs.',
        {"md_in_html"}, 6, "affected syntax in HTML",
    ),
    (
        '<div markdown="1">\n\nA paragraph outside the tabs.\n\n</div>',
        {"md_in_html"}, 6, "affected syntax in HTML",
    ),
    (
        '<div markdown="1">\n\n=== "Platform"\n\n    Text <em>with HTML</em>.\n\n</div>',
        {"md_in_html"}, 6, "affected syntax in HTML",
    ),
    (
        '<div markdown="1">\n\n=== "Platform"\n\n    See \\cite{active}.\n\n</div>',
        {"md_in_html"}, 10, "affected syntax in nested content",
    ),
])
def test_markdown_tab_wrapper_requires_balanced_native_tabs(
    body: str, extensions: set[str], line: int, message: str,
) -> None:
    text = f"# Home\n\n/// steps\n//// step | Platform\n\n{body}\n\n////\n///\n"
    with pytest.raises(PortableError, match=rf"index\.md:{line}: .*{message}"):
        scan("index.md", text, extensions={*_CONTAINER_EXTENSIONS, "prodockit.steps", *extensions})




@pytest.mark.parametrize("directory_urls", [True, False])
def test_portable_step_references_and_caption_order(
    portable_project: Path, directory_urls: bool,
) -> None:
    root = portable_project.parent
    config = portable_project.read_text(encoding="utf-8").replace(
        "[project]", f"[project]\nuse_directory_urls = {str(directory_urls).lower()}"
    )
    portable_project.write_text(config + """
[project.markdown_extensions."prodockit.steps"]
[project.markdown_extensions."pymdownx.blocks.caption"]
types = [
  { name = "figure-caption", prefix = "{}.", classes = "prodockit-figure-caption" },
  { name = "table-caption", prefix = "{}.", classes = "prodockit-table-caption" },
]
""", encoding="utf-8")
    home = root / "docs/index.md"
    home.write_text(
        r"# Home {: #home .unnumbered }" + "\n\n" + r"See \ref{map-in-step}." + "\n",
        encoding="utf-8",
    )
    guide = root / "docs/guide/install.md"
    body = r"""# Guide

![Before](../assets/map.png)
/// figure-caption
Before the procedure
///

/// steps

//// step | Inspect the map

See \ref{map-in-step},
then inspect \autoref{table-in-step} and \ref{map-after}.

![Within](../assets/map.png){ width="65%" }
/// figure-caption
    attrs: {id: map-in-step}

Inside the procedure
///

| Name | Value |
| --- | --- |
| Reading | 12 |
/// table-caption | < #table-in-step
Procedure results
///

```markdown
\ref{untouched}
/// figure-caption | #literal
///
```

////

///

![After](../assets/map.png)
/// figure-caption | #map-after
After the procedure
///
"""
    guide.write_text(body, encoding="utf-8")
    originals = {path: path.read_bytes() for path in (portable_project, home, guide)}
    args = ["build", "--strict", "--clean", "-f", str(portable_project)]
    runner = CliRunner()
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))

    def links(site: Path, page: str, selector: str) -> list[tuple[str, str]]:
        return [(link["href"], link.get_text()) for link in _article(site / page).select(selector)]

    chapter_links = [
        ("#map-in-step", "Figure 1.2"), ("#table-in-step", "Table 1.1"),
        ("#map-after", "Figure 1.3"),
    ]
    target = "guide/install/" if directory_urls else "guide/install.html"
    for site in (root / "site", prepared.site):
        assert links(site, "index.html", ".prodockit-ref") == [(target + "#map-in-step", "Figure 1.2")]
        page = target + "index.html" if directory_urls else target
        assert links(site, page, ".prodockit-steps :is(.prodockit-ref, .prodockit-autoref)") == (
            chapter_links
        )
        soup = _article(site / page)
        assert [figure["id"] for figure in soup.select(".prodockit-steps figure")] == [
            "map-in-step", "table-in-step",
        ]
        assert soup.select_one("#map-in-step")["style"] == "width: 65%;"
        assert soup.select_one("#table-in-step").find(recursive=False).name == "figcaption"
        assert "\\ref{untouched}" in soup.select_one(".prodockit-steps pre").get_text()
        assert soup.select_one("#literal") is None
    assert soup.select("article figure") == _article(root / "site" / page).select("article figure")
    manifest = read_manifest(prepared.manifest)["pages"]["guide/install.md"]
    ref_spans = [span for span in manifest["source_map"] if span["kind"] in {"ref", "autoref"}]
    assert [
        body[span["source_start"]["offset"]:span["source_end"]["offset"]] for span in ref_spans
    ] == [r"\ref{map-in-step}", r"\autoref{table-in-step}", r"\ref{map-after}"]
    validate(prepared, require_receipt=True)
    assert all(path.read_bytes() == data for path, data in originals.items())


@pytest.mark.parametrize(
    ("body", "line", "message"),
    [
        (r"See \cite{target}.", 5, "nested content"),
        (r"\pagebibliography", 5, "nested content"),
        ("## A heading", 5, "top-level ATX"),
        ('Entry\n{: #term data-term="Term" }', 6, "top-level paragraph"),
        ('Entry\n{: #ref data-cite-text="Citation" }', 6, "top-level paragraph"),
        ("```image-hotspots\nimage: a.svg\n```", 5, "nested hotspots"),
        ('=== "Tab"\n\n    See \\cite{target}.', 7, "unsupported syntax"),
        ('![Image](a.svg)\n//// figure-caption | #figure\nCaption\n////', 6,
         "different fence"),
        ('??? note\n\n    ![Image](a.svg)\n    /// figure-caption\n    Caption\n    ///', 8,
         "numbered captions"),
        ('```text title=Example\n\\ref{literal}\n```', 5, "aligned, closed SuperFences"),
        ("```text\nNo closing fence", 4, "unclosed step block"),
    ],
)
def test_steps_refuse_affected_body_syntax(body: str, line: int, message: str) -> None:
    text = f"# Home\n\n/// steps\n//// step | Title\n{body}\n////\n///\n"
    with pytest.raises(PortableError, match=rf"index\.md:{line}: .*{message}"):
        scan("index.md", text, extensions={*_CONTAINER_EXTENSIONS, "prodockit.steps"})


@pytest.mark.parametrize("highlight", [{"use_pygments": False}, {"title_mode": "html"}])
def test_titled_nested_fence_requires_literal_highlighting(highlight: dict[str, str | bool]) -> None:
    body = r"""!!! note

    ```markdown title="Example"
    \ref{literal}
    ```
"""
    extensions = {name: {} for name in _CONTAINER_EXTENSIONS} | {"pymdownx.highlight": highlight}
    with pytest.raises(PortableError, match=r"index\.md:3: .*aligned, closed SuperFences"):
        scan("index.md", body, extensions=extensions)


@pytest.mark.parametrize(
    ("text", "line", "message"),
    [
        ("//// step\nText\n////\n", 1, "must be inside"),
        ("/// steps\n//// step\nText\n///\n////\n", 4, "unmatched steps fence"),
        ("/// steps\n    start: broken\n\n//// step\nText\n////\n///\n", 1, "invalid steps options"),
        ("/// steps\n//// step\n    attrs: {data-term: Example}\n\nText\n////\n///\n", 2,
         "affected syntax in step attributes"),
        ("/// steps\n//// step | See \\ref{target}\nText\n////\n///\n", 2, "nested content"),
        ("/// steps\nBody outside a step.\n///\n", 2, "put procedure content"),
        ('/// steps\n<span id="anchor">Text</span>\n///\n', 2, "put procedure content"),
        ('/// steps\n<a id="anchor" href="#elsewhere"></a>\n///\n', 2, "put procedure content"),
        ('/// steps\n<span id="anchor"></span>\nText.\n///\n', 2, "put procedure content"),
        ('=== "Tab"\n\n    /// steps\n\nHeading elsewhere\n', 3, "unclosed steps"),
    ],
)
def test_steps_report_invalid_boundaries(text: str, line: int, message: str) -> None:
    with pytest.raises(PortableError, match=rf"index\.md:{line}: .*{message}"):
        scan("index.md", text, extensions={*_CONTAINER_EXTENSIONS, "prodockit.steps"})



def _configure_portable_macros(config: Path) -> Path:
    with config.open("a", encoding="utf-8") as file:
        file.write(
            '\n[project.markdown_extensions."zensical.extensions.macros"]\n'
            'module_name = "local_macros"\non_error_fail = true\n'
        )
    module = config.parent / "local_macros.py"
    module.write_text(
        '"""Load the standard Prodockit macros."""\n'
        'from prodockit.zensical_macros import define_env as define_env\n',
        encoding="utf-8",
    )
    return module


@pytest.mark.parametrize(
    ("appendix", "enabled", "css"),
    [(False, True, "counter-reset: h1-count 1"),
     (True, True, 'content: "Appendix A. "'),
     (False, False, 'content: "" !important')],
)
def test_portable_heading_counter_and_native_styling_match(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, appendix: bool, enabled: bool, css: str
) -> None:
    root = portable_project.parent
    module = _configure_portable_macros(portable_project)
    with portable_project.open("a", encoding="utf-8") as file:
        file.write(f'\n[project.extra]\nheading_numbering = {str(enabled).lower()}\n')
    home = root / "docs/index.md"
    home.write_text(
        home.read_text(encoding="utf-8").replace("# Home {: #home .unnumbered }", "# Home {: #home }"),
        encoding="utf-8",
    )
    source = root / "docs/guide/install.md"
    source.write_text(
        ("---\nis_appendix: true\n---\n\n" if appendix else "")
        + "{{ pdk_glossary_style() }}\n"
        + "{{ heading_counter_reset(page) }}\n"
        + "{{ pdk_reference_style() }}\n\n"
        + "`{% raw %}{{ pdk_heading_counter_reset(page) }}{% endraw %}`\n\n"
        + source.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    originals = {path: path.read_bytes() for path in (home, source, module, portable_project)}
    runner = CliRunner()
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    path = "guide/install/index.html"
    baseline = _article(root / "site" / path)
    guard = root / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        """import prodockit.zensical_macros as macros

def forbidden(*args, **kwargs):
    raise AssertionError("legacy macro pre-scan was called")

macros.prescan = forbidden
""",
        encoding="utf-8",
    )
    with monkeypatch.context() as isolated:
        isolated.setenv("PYTHONPATH", str(guard) + os.pathsep + os.environ["PYTHONPATH"])
        prepared = build(str(portable_project))
    portable = _article(prepared.site / path)
    normal_styles = [node.get_text() for node in baseline.select("article > style")]
    assert any(css in style for style in normal_styles)
    assert any("p.reference + p.reference" in style for style in normal_styles)
    assert [node.get_text() for node in portable.select("article > style")] == normal_styles
    assert portable.find("code", string="{{ pdk_heading_counter_reset(page) }}") is not None
    generated = (prepared.config.parent / "docs/guide/install.md").read_text(encoding="utf-8")
    assert "{{ pdk_glossary_style() }}" in generated
    assert "{{ pdk_reference_style() }}" in generated
    spans = read_manifest(prepared.manifest)["pages"]["guide/install.md"]["source_map"]
    span, = [item for item in spans if item["kind"] == "heading-counter-style"]
    begin, end = span["source_start"]["offset"], span["source_end"]["offset"]
    assert originals[source].decode("utf-8")[begin:end] == "{{ heading_counter_reset(page) }}\n"
    assert "{{ heading_counter_reset(page) }}" not in generated
    assert read_manifest(prepared.manifest)["generated_hashes"]["macros.py"]
    assert all(path.read_bytes() == data for path, data in originals.items())
    validate(prepared, require_receipt=True)
    switched = runner.invoke(main, args)
    assert switched.exit_code == 0, switched.output
    assert [node.get_text() for node in _article(root / "site" / path).select("article > style")] == (
        normal_styles
    )
    (prepared.config.parent / "macros.py").write_text("changed", encoding="utf-8")
    with pytest.raises(PortableError, match="prepared input changed"):
        validate(prepared)


def test_portable_empty_heading_attributes_match_ordinary_build(portable_project: Path) -> None:
    root = portable_project.parent
    guide = root / "docs/guide/install.md"
    guide.write_text(
        guide.read_text(encoding="utf-8").replace(
            "## Installation",
            "## Installation {: }\n\n"
            "## Compact {:}\n\n"
            "## Spaced { : }\n\n"
            "## Empty {}\n\n"
            "## Empty { }\n\n"
            '## Explicit {: #named data-note="preserved" }',
        ),
        encoding="utf-8",
    )
    authored = guide.read_bytes()
    ordinary = CliRunner().invoke(main, ["build", "--clean", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    for path in ("guide/install/index.html", "search.json"):
        assert (prepared.site / path).read_bytes() == (root / "site" / path).read_bytes()
    built = _article(prepared.site / "guide/install/index.html")
    assert [tag["id"] for tag in built.select("article h2")] == [
        "installation", "compact", "spaced", "empty", "empty_1", "named",
    ]
    assert built.select_one("article a.prodockit-ref")["href"] == "#installation"
    assert guide.read_bytes() == authored
    validate(prepared, require_receipt=True)


def test_heading_ids_and_slugged_links_match_in_both_modes(portable_project: Path) -> None:
    root = portable_project.parent
    with (root / "docs/index.md").open("a", encoding="utf-8") as home:
        home.write(
            "\nCompare \\ref{Author-Slug}, \\ref{cafe-guide}, \\ref{resume} and \\autoref{resume_1}.\n"
        )
    with (root / "docs/guide/install.md").open("a", encoding="utf-8") as guide:
        guide.write(
            "\n## Café guide {: #Author-Slug }\n\n## Café guide\n\n## Résumé\n\n## Résumé\n"
        )
    ordinary = CliRunner().invoke(main, ["build", "--clean", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    portable = build(str(portable_project))
    route = "guide/install/"
    ids = ["installation", "Author-Slug", "cafe-guide", "resume", "resume_1"]
    for site in (root / "site", portable.site):
        page = _article(site / route / "index.html")
        headings = page.select("article h2")
        assert [heading["id"] for heading in headings] == ids
        assert [heading.select_one("a.headerlink")["href"] for heading in headings] == [
            f"#{ident}" for ident in ids
        ]
        contents = page.select("nav.md-nav--secondary")
        assert contents
        for menu in contents:
            assert [link["href"] for link in menu.select('a[href^="#"]')] == [
                f"#{ident}" for ident in ids
            ]

        links = _article(site / "index.html").select("article a.prodockit-ref, a.prodockit-autoref")
        assert [(link["href"], link.get_text()) for link in links[-4:]] == [
            (f"{route}#Author-Slug", "1.2 Café guide"),
            (f"{route}#cafe-guide", "1.3 Café guide"),
            (f"{route}#resume", "1.4 Résumé"),
            (f"{route}#resume_1", "1.5 Résumé"),
        ]
        search = json.loads((site / "search.json").read_bytes())
        assert {
            item["location"] for item in search["items"] if item["location"].startswith(f"{route}#")
        } == {f"{route}#{ident}" for ident in ids}

    for name in ("index.html", f"{route}index.html", "search.json"):
        assert (portable.site / name).read_bytes() == (root / "site" / name).read_bytes(), name


@pytest.mark.parametrize(
    ("setting", "ident"),
    [
        ('\n[project.markdown_extensions.toc.slugify]\n'
         'object = "pymdownx.slugs.slugify"\n'
         '[project.markdown_extensions.toc.slugify.kwds]\ncase = "lower"\n', "café-guide"),
        ('\nseparator = "_"\n', "cafe_guide"),
    ],
    ids=["configured-slug-function", "custom-separator"],
)
def test_custom_slugging_stays_available_in_ordinary_mode(
    portable_project: Path, setting: str, ident: str,
) -> None:
    config = portable_project.read_text(encoding="utf-8").replace(
        "permalink = true\n", "permalink = true\n" + setting
    )
    portable_project.write_text(config, encoding="utf-8")
    root = portable_project.parent
    with (root / "docs/guide/install.md").open("a", encoding="utf-8") as guide:
        guide.write("\n## Café guide\n")
    with (root / "docs/index.md").open("a", encoding="utf-8") as home:
        home.write(f"\nSee \\ref{{{ident}}}.\n")
    runner = CliRunner()
    options = ["-f", str(portable_project)]
    portable = runner.invoke(main, ["-p", "prepare", *options])
    assert portable.exit_code != 0
    assert "custom slugging is outside the feasibility prototype" in portable.output
    assert not (root / ".pdk/portable/generations").exists()

    ordinary = runner.invoke(main, ["build", "--clean", "--strict", *options])
    assert ordinary.exit_code == 0, ordinary.output
    page = _article(root / "site/guide/install/index.html")
    assert page.select_one("article h2:last-of-type")["id"] == ident
    reference = _article(root / "site/index.html").select("article a.prodockit-ref")[-1]
    assert urllib.parse.unquote(reference["href"]) == f"guide/install/#{ident}"


def test_portable_rejects_ambiguous_heading_ids_across_pages(portable_project: Path) -> None:
    root = portable_project.parent
    with (root / "docs/references.md").open("a", encoding="utf-8") as page:
        page.write("\n## Installation\n")
    result = CliRunner().invoke(main, ["-p", "prepare", "-f", str(portable_project)])
    assert result.exit_code != 0
    assert (
        "heading id 'installation' is already registered from 'guide/install.md'; "
        "cannot also register it from 'references.md'"
    ) in result.output


def test_portable_heading_with_raw_html_matches_ordinary_build(portable_project: Path) -> None:
    root = portable_project.parent
    home = root / "docs/index.md"
    heading = '# <span class="hero">Home</span> <br>User Guide'
    home.write_text(
        home.read_text().replace("# Home {: #home .unnumbered }", heading + " {: .unnumbered }"),
        encoding="utf-8",
    )
    guide = root / "docs/guide/install.md"
    guide.write_text(guide.read_text().replace("#home", "#home-user-guide").replace(
        r"\ref{home}", r"\ref{home-user-guide}"
    ), encoding="utf-8")

    ordinary = CliRunner().invoke(main, ["build", "--clean", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    baseline = _article(root / "site/index.html").select_one("article h1")
    portable = _article(prepared.site / "index.html").select_one("article h1")
    assert portable == baseline
    assert portable is not None
    assert portable["id"] == "home-user-guide"
    assert portable.select_one("br") is not None
    assert heading in (prepared.config.parent / "docs/index.md").read_text()
    path = "guide/install/index.html"
    selector = 'article a[href$="#home-user-guide"]'
    baseline_reference = _article(root / "site" / path).select_one(selector)
    assert baseline_reference is not None
    assert _article(prepared.site / path).select_one(selector) == baseline_reference
    validate(prepared, require_receipt=True)


@pytest.mark.parametrize("template", [
    "{{ make_heading() }}", "{% for item in data %}\n# Heading\n{% endfor %}",
    "```jinja\n{{ pdk_heading_counter_reset(page) }}\n```",
    "Inline {{ pdk_heading_counter_reset(page) }}",
    "{{ pdk_heading_counter_reset(page) }}\nSame paragraph",
])
def test_portable_refuses_unqualified_macro_rendering(portable_project: Path, template: str) -> None:
    _configure_portable_macros(portable_project)
    page = portable_project.parent / "docs/index.md"
    page.write_text(f"# Home\n\n{template}\n", encoding="utf-8")
    with pytest.raises(PortableError, match=r"index\.md:[34]: (unsupported template|put portable)"):
        prepare(str(portable_project))



@pytest.mark.parametrize(("variant", "heading"), [
    ("preview", "Preview installation"), ("stable", "Stable installation"),
])
def test_generic_capture_based_conditionals_match_native_output(
    portable_project: Path, variant: str, heading: str,
) -> None:
    root = portable_project.parent
    _configure_portable_macros(portable_project)
    with portable_project.open("a", encoding="utf-8") as file:
        file.write(
            '\n[project.extra]\nvariant = "fallback"\n'
            '[project.extra.features]\nready = true\n'
        )
    home = root / "docs/index.md"
    home.write_text("# Home {: .unnumbered }\n\nSee \\ref{install}.\n", encoding="utf-8")
    guide = root / "docs/guide/install.md"
    body = """---
variant: %s
switch_label: off
minimum_steps: 012
---

# Guide

## {% if variant == "preview" and features.ready %}Preview{% elif variant in ["stable"] %}Stable{% else %}Unexpected{% endif %} installation {: #install }

{% if extra.variant == "fallback" %}
{% if not optional_feature and switch_label == "off" and minimum_steps == 12 %}
See \\ref{install} from this branch.
{% else %}
A hidden \\ref{missing}.
{% endif %}
{% endif %}

| Build |
| --- |
{% if variant == "preview" -%}
| Preview row |
{% else -%}
| Stable row |
{% endif -%}
| Always |

Current    {%- if variant == "preview" %} preview{% else %} stable{% endif %}.

`{% raw %}{% if show_example %}{% endif %}{% endraw %}`
""".replace("%s", variant)
    authored = body.replace("\n", "\r\n")
    guide.write_bytes(authored.encode("utf-8"))
    args = ["build", "--strict", "--clean", "-f", str(portable_project)]
    runner = CliRunner()
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    for site in (root / "site", prepared.site):
        page = _article(site / "guide/install/index.html")
        assert page.select_one("h2#install").get_text().removesuffix("¶") == heading
        assert page.select_one(".prodockit-ref").get_text() == f"1.1 {heading}"
        assert page.select_one("code").get_text() == "{% if show_example %}{% endif %}"
        assert "A hidden" not in page.select_one("article").get_text()
        assert [cell.get_text() for cell in page.select("table td")] == [
            f"{variant.title()} row", "Always",
        ]
        assert any(p.get_text() == f"Current {variant}." for p in page.select("article p"))
    manifest = read_manifest(prepared.manifest)["pages"]["guide/install.md"]
    span, = [span for span in manifest["source_map"] if span["kind"] == "ref"]
    left, right = span["source_start"]["offset"], span["source_end"]["offset"]
    assert authored[left:right] == r"\ref{install}"
    assert guide.read_bytes() == authored.encode("utf-8")
    validate(prepared, require_receipt=True)
    switched = runner.invoke(main, args)
    assert switched.exit_code == 0, switched.output



def test_portable_raw_fenced_template_in_numbered_list(portable_project: Path) -> None:
    _configure_portable_macros(portable_project)
    root = portable_project.parent
    guide = root / "docs/guide/install.md"
    with guide.open("a", encoding="utf-8") as stream:
        stream.write(r"""
1. Add the template.

    {% raw %}
    ```html
    {% extends "base.html" %}
    <span>{{ config.extra.example }}</span>
    \ref{literal-example}
    ```
    {% endraw %}

    See \ref{installation}.
""")

    args = ["build", "--strict", "--clean", "-f", str(portable_project)]
    ordinary = CliRunner().invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    output = "guide/install/index.html"
    assert (root / "site" / output).read_bytes() == (prepared.site / output).read_bytes()
    item = _article(prepared.site / output).select_one("article ol li")
    literal = item.select_one("pre code").get_text()
    assert '{% extends "base.html" %}' in literal
    assert "{{ config.extra.example }}" in literal
    assert r"\ref{literal-example}" in literal
    assert item.select_one("a.prodockit-ref")["href"] == "#installation"


def test_portable_cover_macros_use_authored_checkout_and_invalidate_output(
    portable_project: Path,
) -> None:
    root = portable_project.parent
    _configure_portable_macros(portable_project)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    url = "https://example.test/author/project"
    subprocess.run(["git", "remote", "add", "origin", f"{url}.git"], cwd=root, check=True)
    stamp = root / ".prodockit-template"
    stamp.write_text('revision = "fixture"\napplied_release = "1.2.3"\n', encoding="utf-8")
    source = root / "docs/index.md"
    cover = source.read_text(encoding="utf-8") + (
        "\n<p>{{ config.site_name }}</p>\n\n"
        "<p>Word count: {{ pdk_word_count }}</p>\n\n"
        "{% if pdk_applied_release or pdk_repo_url %}\n"
        "<p>{% if pdk_applied_release %}Release: {{ pdk_applied_release }}{% endif %}"
        "{% if pdk_applied_release and pdk_repo_url %}<br>{% endif %}"
        '{% if pdk_repo_url %}Repo: <a href="{{ pdk_repo_url }}">{{ pdk_repo_url }}</a>{% endif %}</p>\n'
        "{% endif %}\n"
    )
    source.write_text(cover, encoding="utf-8")
    excluded = root / "docs/references.md"
    excluded.write_text(
        "---\nexclude_from_word_count: true\n---\n\n# References {: .unnumbered }\n\nIgnored words.\n",
        encoding="utf-8",
    )
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    runner = CliRunner()
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    ordinary_article = _article(root / "site/index.html").select_one("article")
    article = _article(prepared.site / "index.html").select_one("article")
    assert article == ordinary_article
    assert article is not None
    assert "Release: 1.2.3" in article.get_text()
    assert article.select_one(f'a[href="{url}"]') is not None
    assert source.read_text(encoding="utf-8") == cover
    validate(prepared, require_receipt=True)

    stamp.write_text('revision = "fixture"\napplied_release = "1.2.4"\n', encoding="utf-8")
    with pytest.raises(PortableError, match="stale"):
        validate(prepared)
    updated = build(str(portable_project))
    assert "Release: 1.2.4" in _article(updated.site / "index.html").get_text()
    subprocess.run(["git", "remote", "remove", "origin"], cwd=root, check=True)
    with pytest.raises(PortableError, match="stale"):
        validate(updated)
    switched = runner.invoke(main, args)
    assert switched.exit_code == 0, switched.output
    ordinary_article = _article(root / "site/index.html").select_one("article")
    rebuilt = build(str(portable_project))
    assert _article(rebuilt.site / "index.html").select_one("article") == ordinary_article


def test_portable_git_short_tag_matches_native_and_invalidates_output(portable_project: Path) -> None:
    root = portable_project.parent
    _configure_portable_macros(portable_project)

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=Portable test", "-c", "user.email=test@example.test",
             "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
            cwd=root, check=True, capture_output=True,
        )

    git("init")
    git("commit", "--allow-empty", "-m", "Initial")
    homepage = root / "docs/index.md"
    authored = homepage.read_text(encoding="utf-8") + """
{% if git.short_tag %}
<p class="release">Release: {{ git.short_tag }}</p>
{% endif %}
"""
    homepage.write_text(authored, encoding="utf-8")
    args = ["build", "--strict", "--clean", "-f", str(portable_project)]
    runner = CliRunner()

    def check_release(tag: str) -> Prepared:
        ordinary = runner.invoke(main, args)
        assert ordinary.exit_code == 0, ordinary.output
        prepared = build(str(portable_project))
        expected = _article(root / "site/index.html").select_one(".release")
        rendered = _article(prepared.site / "index.html").select_one(".release")
        assert rendered == expected
        if tag:
            assert rendered.get_text() == f"Release: {tag}"
        else:
            assert rendered is None
        assert read_manifest(prepared.manifest)["git_short_tag"] == tag
        validate(prepared, require_receipt=True)
        return prepared

    untagged = check_release("")
    git("tag", "v1.2.3")
    git("commit", "--allow-empty", "-m", "After the tag")
    with pytest.raises(PortableError, match="portable output is stale"):
        validate(untagged)
    tagged = check_release("v1.2.3")
    source_map = read_manifest(tagged.manifest)["pages"]["index.md"]["source_map"]
    release, = [entry for entry in source_map if entry["kind"] == "git-short-tag"]
    assert authored[release["source_start"]["offset"]:release["source_end"]["offset"]] == (
        "{{ git.short_tag }}"
    )
    assert homepage.read_text(encoding="utf-8") == authored


@pytest.mark.parametrize(("conditional", "message"), [
    ("{% if git.branch %}Text{% endif %}", "only git.short_tag is captured"),
    ("{% if generate() %}Text{% endif %}", "unsupported conditional expression"),
    ("{% if feature %}Text", "invalid macro template"),
    ("{% if false %}{{ broken( }}{% endif %}", "invalid macro template"),
])
def test_portable_conditionals_reject_unavailable_context(
    portable_project: Path, conditional: str, message: str,
) -> None:
    _configure_portable_macros(portable_project)
    page = portable_project.parent / "docs/index.md"
    page.write_text("# Home\n\n" + conditional + "\n", encoding="utf-8")
    with pytest.raises(PortableError, match=rf"index\.md:3: .*{message}"):
        prepare(str(portable_project))


def test_conditional_diagnostics_keep_original_line(portable_project: Path) -> None:
    _configure_portable_macros(portable_project)
    page = portable_project.parent / "docs/index.md"
    page.write_text(
        "# Home\n\n{% if optional %}\nA hidden line.\nAnother line.\n"
        "{% else %}\nSee \\ref{missing}.\n{% endif %}\n",
        encoding="utf-8",
    )
    with pytest.raises(PortableError, match=r"index\.md:7: unresolved reference 'missing'"):
        prepare(str(portable_project))


def test_portable_branding_matches_native_and_captures_profile(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = portable_project.parent
    _configure_portable_macros(portable_project)
    assets = root / "docs/assets"
    (assets / "default.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (assets / "partner.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12"/>'
    )
    default_bytes = (assets / "default.svg").read_bytes()
    (assets / "brand.svg").write_bytes(default_bytes)
    with portable_project.open("a", encoding="utf-8") as config:
        config.write("""
[project.extra.pdk_branding.default.variables]
audience = "public"

[project.extra.pdk_branding.default.assets]
"assets/brand.svg" = "assets/default.svg"

[project.extra.pdk_branding.hosts."example.net".variables]
audience = "partner"

[project.extra.pdk_branding.hosts."example.net".assets]
"assets/brand.svg" = "assets/partner.svg"
""")
    home = root / "docs/index.md"
    with home.open("a", encoding="utf-8") as source:
        source.write("""
{% if audience == "partner" %}
Partner readers.
{% else %}
Public readers.
{% endif %}

![Brand](assets/brand.svg)
""")
    runner = CliRunner()
    args = ["build", "--clean", "--strict", "-f", str(portable_project)]
    monkeypatch.setenv("CI_SERVER_HOST", "docs.notexample.net")
    unbranded = build(str(portable_project))
    assert "Public readers." in _article(unbranded.site / "index.html").get_text()
    assert (assets / "brand.svg").read_bytes() == default_bytes
    monkeypatch.setenv("CI_SERVER_HOST", "git.example.net")
    with pytest.raises(PortableError, match="portable output is stale"):
        validate(unbranded, require_receipt=True)
    prepared = build(str(portable_project))
    assert "Partner readers." in _article(prepared.site / "index.html").get_text()
    assert (assets / "brand.svg").read_bytes() == default_bytes
    ordinary = runner.invoke(main, args)
    assert ordinary.exit_code == 0, ordinary.output
    assert _article(root / "site/index.html") == _article(prepared.site / "index.html")
    assert (root / "site/assets/brand.svg").read_bytes() == (
        prepared.site / "assets/brand.svg"
    ).read_bytes() == (assets / "partner.svg").read_bytes()
    assert (prepared.config.parent / ".inputs/docs/assets/brand.svg").read_bytes() == (
        assets / "partner.svg"
    ).read_bytes()
    validate(prepared, require_receipt=True)


def test_portable_refuses_project_macro_initialisation(portable_project: Path) -> None:
    module = _configure_portable_macros(portable_project)
    with module.open("a", encoding="utf-8") as file:
        file.write("\nprint('custom startup')\n")
    with pytest.raises(PortableError, match="plain define_env re-export"):
        prepare(str(portable_project))


@pytest.mark.parametrize("theme_path", ["theme-overrides", "docs/theme-overrides"])
def test_custom_theme_build_parity_and_freshness(portable_project: Path, theme_path: str) -> None:
    from prodockit.project_config import load_project_config

    root = portable_project.parent
    config = portable_project.read_text(encoding="utf-8").replace(
        "[project.theme]", f'[project.theme]\ncustom_dir = "{theme_path}"'
    )
    portable_project.write_text(config, encoding="utf-8")
    overrides = root / theme_path
    (overrides / "partials").mkdir(parents=True)
    (overrides / "main.html").write_text(
        '{% extends "base.html" %}\n'
        '{% block extrahead %}{{ super() }}\n'
        '{% include "partials/portable-marker.html" %}\n'
        '{% endblock %}',
        encoding="utf-8",
    )
    marker = '<meta name="portable-theme" content="original">'
    partial = overrides / "partials/portable-marker.html"
    partial.write_text(marker, encoding="utf-8")

    runner = CliRunner()
    ordinary = runner.invoke(main, ["build", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    generation = prepared.config.parent
    prepared_data = load_project_config(prepared.config).project
    captured = generation / prepared_data["theme"]["custom_dir"]
    assert captured.is_relative_to(generation / ".inputs")
    assert marker in (root / "site/index.html").read_text(encoding="utf-8")
    assert marker in (prepared.site / "index.html").read_text(encoding="utf-8")
    assert read_manifest(prepared.manifest)["captured_inputs"][str(partial)] == (
        captured.relative_to(generation) / "partials/portable-marker.html"
    ).as_posix()
    validate(prepared, require_receipt=True)
    assert portable_project.read_text(encoding="utf-8") == config
    assert partial.read_text(encoding="utf-8") == marker

    partial.write_text(marker.replace("original", "revised"), encoding="utf-8")
    with pytest.raises(PortableError, match="stale"):
        validate(prepared)
    updated = build(str(portable_project))
    assert 'content="revised"' in (updated.site / "index.html").read_text(encoding="utf-8")
    assert marker in (prepared.site / "index.html").read_text(encoding="utf-8")
    (captured / "partials/portable-marker.html").write_text("tampered", encoding="utf-8")
    with pytest.raises(PortableError, match="prepared input changed"):
        validate(prepared, fresh=False)


def test_custom_icons_match_ordinary_build_and_are_captured(portable_project: Path) -> None:
    root = portable_project.parent
    config = portable_project.read_text().replace(
        "[project.theme]", '[project.theme]\ncustom_dir = "theme-overrides"'
    ) + """
[project.markdown_extensions."pymdownx.emoji"]
emoji_index = "zensical.extensions.emoji.twemoji"
emoji_generator = "zensical.extensions.emoji.to_svg"
options.custom_icons = ["theme-overrides/.icons", "assets/icon library", "optional-icons"]
"""
    portable_project.write_text(config, encoding="utf-8")
    page = root / "docs/index.md"
    page.write_text(
        page.read_text() + "\n:tools-branch: :tools-merge: :material-home:\n", encoding="utf-8"
    )
    theme_icon = root / "theme-overrides/.icons/tools/branch.svg"
    fallback = root / "assets/icon library/tools/branch.svg"
    standalone = fallback.with_name("merge.svg")
    for path, marker in ((theme_icon, "preferred"), (fallback, "fallback"), (standalone, "merge")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" data-icon="{marker}">'
            '<path d="M0 0 L16 16"/></svg>', encoding="utf-8",
        )

    ordinary = CliRunner().invoke(main, ["build", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    selector = "article .twemoji > svg"
    ordinary_icons = _article(root / "site/index.html").select(selector)
    assert [icon.get("data-icon") for icon in ordinary_icons] == ["preferred", "merge", None]
    assert _article(prepared.site / "index.html").select(selector) == ordinary_icons
    manifest = read_manifest(prepared.manifest)
    expected = manifest["captured_inputs"][str(standalone)]
    assert (prepared.config.parent / expected).read_bytes() == standalone.read_bytes()
    assert portable_project.read_text() == config
    validate(prepared, require_receipt=True)

    standalone.write_text(standalone.read_text().replace('data-icon="merge"', 'data-icon="revised"'))
    with pytest.raises(PortableError, match="stale"):
        validate(prepared)
    updated = build(str(portable_project))
    assert _article(updated.site / "index.html").select_one('article svg[data-icon="revised"]')
    assert _article(prepared.site / "index.html").select_one('article svg[data-icon="merge"]')


def test_custom_theme_rejects_symlinked_template(portable_project: Path) -> None:
    root = portable_project.parent
    source = portable_project.read_text(encoding="utf-8").replace(
        "[project.theme]", '[project.theme]\ncustom_dir = "overrides"'
    )
    portable_project.write_text(source, encoding="utf-8")
    theme = root / "overrides"
    theme.mkdir()
    try:
        (theme / "main.html").symlink_to(root / "docs/index.md")
    except OSError as error:
        pytest.skip(f"cannot create a symlink: {error}")
    with pytest.raises(PortableError, match="symlinked source"):
        prepare(str(portable_project))



@pytest.mark.parametrize("name", ["legal/LICENCE.txt", "docs/assets/example.txt"])
def test_native_fenced_snippet_parity(portable_project: Path, name: str) -> None:
    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions.pymdownx.snippets]\n')
    source = root / "docs/index.md"
    with source.open("a", encoding="utf-8") as page:
        page.write(f'\n```text\n--8<-- "{name}"\n```\n')
    included = root / name
    included.parent.mkdir(parents=True, exist_ok=True)
    included.write_text("Licence example\n# Still code\n\\ref{also-code}\n", encoding="utf-8")

    runner = CliRunner()
    ordinary = runner.invoke(main, ["build", "--strict", "-f", str(portable_project)])
    assert ordinary.exit_code == 0, ordinary.output
    prepared = build(str(portable_project))
    assert str(included) in read_manifest(prepared.manifest)["input_hashes"]
    assert f'--8<-- "{name}"' in (prepared.config.parent / "docs/index.md").read_text(
        encoding="utf-8"
    )
    standard_blocks = _article(root / "site/index.html").select("pre")
    prepared_blocks = _article(prepared.site / "index.html").select("pre")
    assert [block.get_text() for block in standard_blocks] == [
        block.get_text() for block in prepared_blocks
    ]
    assert any("# Still code" in block.get_text() for block in prepared_blocks)
    validate(prepared, require_receipt=True)
    included.write_text("Updated licence\n", encoding="utf-8")
    with pytest.raises(PortableError, match="stale"):
        validate(prepared)
    updated = build(str(portable_project))
    assert "Updated licence" in (updated.site / "index.html").read_text(encoding="utf-8")
    assert "Licence example" in (prepared.site / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("directive", "body", "message"),
    [
        ('--8<-- "example.txt"', "Text", "whole-file includes in fences"),
        ('```text\n--8<-- "example.txt"\n```', "```\n# Heading",
         "introduce a fence or an include"),
        ('```text\n--8<-- "example.txt:1"\n```', "Text", "project-relative file path"),
        ('```text\n--8<-- "../example.txt"\n```', "Text", "project-relative file path"),
    ],
)
def test_portable_snippets_reject_unproved_expansion(
    portable_project: Path, directive: str, body: str, message: str,
) -> None:
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions.pymdownx.snippets]\n')
    root = portable_project.parent
    (root / "docs/index.md").write_text(f"# Home\n\n{directive}\n", encoding="utf-8")
    (root / "example.txt").write_text(body, encoding="utf-8")
    with pytest.raises(PortableError, match=rf"index\.md:[34]: .*{message}"):
        prepare(str(portable_project))



def test_stale_inputs_and_missing_output_are_detected(portable_project: Path) -> None:
    prepared = build(str(portable_project))
    (prepared.site / "guide/install/index.html").unlink()
    with pytest.raises(PortableError, match="build is incomplete"):
        validate(prepared)
    source = portable_project.parent / "docs/index.md"
    source.write_text(source.read_text() + "\nNew content\n")
    with pytest.raises(PortableError, match="stale"):
        validate(prepared)


def test_unresolved_target_does_not_replace_existing_output(portable_project: Path) -> None:
    good = build(str(portable_project))
    previous = (good.site / "index.html").read_bytes()
    source = portable_project.parent / "docs/index.md"
    source.write_text(source.read_text().replace("ref{installation}", "ref{missing}"))
    with pytest.raises(PortableError, match=r"index\.md:3: unresolved reference"):
        build(str(portable_project))
    assert (good.site / "index.html").read_bytes() == previous


def test_generated_input_tampering_is_detected(portable_project: Path) -> None:
    prepared = build(str(portable_project))
    (prepared.config.parent / "docs/index.md").write_text("changed")
    with pytest.raises(PortableError, match="prepared input changed"):
        validate(prepared)


def test_wrong_reference_label_is_rejected(portable_project: Path) -> None:
    prepared = build(str(portable_project))
    page = prepared.site / "index.html"
    page.write_text(page.read_text().replace(">1.1 Installation</a>", ">??</a>"))
    with pytest.raises(PortableError, match="label changed"):
        validate(prepared)


def test_image_dependency_invalidates_output(portable_project: Path) -> None:
    prepared = build(str(portable_project))
    Image.new("RGB", (400, 200)).save(portable_project.parent / "docs/assets/map.png")
    with pytest.raises(PortableError, match="stale"):
        validate(prepared)


def test_heading_rendering_drift_is_rejected(portable_project: Path) -> None:
    prepared = build(str(portable_project))
    page = prepared.site / "guide/install/index.html"
    page.write_text(
        page.read_text().replace('id="installation">Installation', 'id="installation">Changed')
    )
    with pytest.raises(PortableError, match="differs from its collected text"):
        validate(prepared)


@pytest.mark.parametrize("startup_error", [None, PortableError, OSError])
def test_preview_handles_edits_during_startup_and_failed_replacement(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch, startup_error: type[Exception] | None
) -> None:
    from prodockit.portable import project

    starts = []
    contents = []
    processes = []
    reports = []
    source = portable_project.parent / "docs/guide/install.md"

    def start(prepared, address):
        starts.append(prepared)
        contents.append((prepared.site / "guide/install/index.html").read_text())
        if len(starts) == 1:
            # The first validated generation is already built at this point.
            source.write_text(source.read_text().replace(
                "## Installation", "## During startup {: #installation }"
            ))
        elif len(starts) == 2 and startup_error is not None:
            raise startup_error("replacement preview could not start")
        process = Mock(spec=subprocess.Popen)
        process.poll.return_value = None
        processes.append(process)
        return process

    def report(message):
        reports.append(message)
        if "updated" in message:
            raise KeyboardInterrupt

    polls = 0
    clock = 0.0

    def tick(_):
        nonlocal polls, clock
        polls += 1
        clock += 5 if polls == 3 else 0.5
        if polls == 3:
            assert len(starts) == 3  # Retried only after allowing the old preview to run.
        if polls > 3:
            pytest.fail("the preview did not retry the unchanged source snapshot")

    monkeypatch.setattr(project, "_start", start)
    monkeypatch.setattr(project.time, "sleep", tick)
    monkeypatch.setattr(project.time, "monotonic", lambda: clock)
    with pytest.raises(KeyboardInterrupt):
        project.serve(str(portable_project), report=report)
    assert len(starts) == (4 if startup_error is not None else 2)
    assert "During startup" in contents[-1]
    if startup_error is not None:
        assert starts[2] == starts[0]
        assert not starts[1].config.parent.exists()
        assert sum("replacement preview could not start" in report for report in reports) == 1
    for process in processes:
        process.terminate.assert_called_once()
    assert not (portable_project.parent / ".pdk/portable/lock").exists()


def test_failed_build_discards_only_its_candidate(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.portable import project

    previous = build(str(portable_project))
    old_site = (previous.site / "index.html").read_bytes()
    candidates = []

    def fail(prepared, **_options):
        candidates.append(prepared)
        prepared.site.mkdir()
        (prepared.site / "index.html").write_text("incomplete", encoding="utf-8")
        raise PortableError("validation failed")

    monkeypatch.setattr(project, "_build", fail)
    with pytest.raises(PortableError, match="validation failed"):
        build(str(portable_project))
    assert len(candidates) == 1 and not candidates[0].config.parent.exists()
    assert (previous.site / "index.html").read_bytes() == old_site


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="requires real Pandoc citeproc")
def test_preview_rebuilds_when_only_the_bibliography_changes(
    portable_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prodockit.portable import project

    root = portable_project.parent
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions."prodockit.bibliography"]\n')
    source = root / "docs/index.md"
    with source.open("a", encoding="utf-8") as page:
        page.write("\nSee \\cite{guide}.\n\n\\pagebibliography\n")
    original = source.read_bytes()
    bibliography = root / "references.bib"
    before = "@book{guide, title={Guide}, author={Doe, Jane}, year={2025}}\n"
    bibliography.write_text(before, encoding="utf-8")
    labels = []

    def start(prepared, _address):
        soup = _article(prepared.site / "index.html")
        labels.append(soup.select_one(".prodockit-bib-cite").get_text())
        if len(labels) == 1:
            bibliography.write_text(before.replace("2025", "2026"), encoding="utf-8")
        child = Mock(spec=subprocess.Popen)
        child.poll.return_value = None
        return child

    def report(message):
        if "updated" in message:
            raise KeyboardInterrupt

    polls = 0

    def tick(_):
        nonlocal polls
        polls += 1
        if polls > 3:
            pytest.fail("editing the bibliography did not trigger a preview rebuild")

    monkeypatch.setattr(project, "_start", start)
    monkeypatch.setattr(project.time, "sleep", tick)
    pandoc = shutil.which("pandoc")
    assert pandoc
    with pytest.raises(KeyboardInterrupt):
        project.serve(str(portable_project), pandoc=Path(pandoc), report=report)
    assert labels == ["(Doe 2025)", "(Doe 2026)"]
    assert source.read_bytes() == original


def _interrupt_live_preview(process: subprocess.Popen) -> None:
    try:
        if process.poll() is not None:
            return
        if os.name == "nt":
            # Ctrl+C is delivered to an entire console on Windows. Attach a
            # helper to this preview's private console so only the test's
            # Prodockit and Zensical processes receive the event.
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    """
import ctypes
import sys

console = ctypes.WinDLL("kernel32", use_last_error=True)
console.FreeConsole()
if not console.AttachConsole(int(sys.argv[1])):
    raise ctypes.WinError(ctypes.get_last_error())
if not console.SetConsoleCtrlHandler(None, True):
    raise ctypes.WinError(ctypes.get_last_error())
if not console.GenerateConsoleCtrlEvent(0, 0):
    raise ctypes.WinError(ctypes.get_last_error())
""",
                    str(process.pid),
                ],
                check=True,
                timeout=10,
            )
        else:
            process.send_signal(signal.SIGINT)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
            else:
                process.kill()
            process.wait(timeout=10)


@pytest.fixture
def preview_address() -> str:
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        return f"127.0.0.1:{available.getsockname()[1]}"


@contextmanager
def _live_preview(
    config: Path, address: str, log: Path, *, portable: bool = True, pandoc: str | None = None
) -> Iterator[subprocess.Popen]:
    command = [sys.executable, "-m", "prodockit"]
    if portable:
        command.append("-p")
    command.extend(["serve", "-f", str(config), "-a", address])
    if pandoc is not None:
        command.extend(["--pandoc", pandoc])
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            command,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        try:
            yield process
        finally:
            _interrupt_live_preview(process)
        assert process.returncode == 0, log.read_text(encoding="utf-8", errors="replace")


def _await_preview(
    process: subprocess.Popen, log: Path, description: str, matches: Callable[[], bool]
) -> None:
    until = time.monotonic() + 25
    while time.monotonic() < until:
        assert process.poll() is None, log.read_text(encoding="utf-8", errors="replace")
        try:
            if matches():
                return
        except OSError:
            # The listener can briefly be unavailable during a generation swap.
            pass
        time.sleep(0.1)
    pytest.fail(f"preview did not serve {description}: {log.read_text(encoding='utf-8', errors='replace')}")


def test_live_preview_rebuild_recovery_and_switching(
    portable_project: Path, preview_address: str,
    disable_private_context: Callable[[], None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = portable_project.parent
    address = preview_address
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def fetch() -> str:
        try:
            with opener.open(f"http://{address}/", timeout=0.5) as response:
                soup = BeautifulSoup(response.read(), "html.parser")
            link = soup.select_one("a.prodockit-ref")
            return link.get_text() if link is not None else ""
        except (OSError, urllib.error.URLError):
            return ""

    def await_value(expected: str, process: subprocess.Popen, log: Path) -> None:
        _await_preview(process, log, repr(expected), lambda: fetch() == expected)

    def await_error(message: str, process: subprocess.Popen) -> None:
        until = time.monotonic() + 15
        while time.monotonic() < until:
            assert process.poll() is None, log.read_text()
            if message in log.read_text():
                return
            time.sleep(0.1)
        pytest.fail(f"preview did not report {message!r}: {log.read_text()}")

    def status(path: str) -> int:
        try:
            with opener.open(f"http://{address}/{path}", timeout=2) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    source = root / "docs/guide/install.md"
    log = root / "preview.log"
    normal_path = os.environ["PYTHONPATH"]
    disable_private_context()
    with _live_preview(portable_project, address, log) as process:
        await_value("1.1 Installation", process, log)
        source.write_text(
            source.read_text().replace(
                "## Installation", "## Updated installation {: #installation }"
            )
        )
        await_value("1.1 Updated installation", process, log)
        edited = source.read_text()
        source.write_text("---\ntitle: [\n---\n\n" + edited)
        await_error("invalid YAML front matter", process)
        assert fetch() == "1.1 Updated installation"
        source.write_text(edited)
        home = root / "docs/index.md"
        original = home.read_text()
        home.write_text(original.replace("ref{installation}", "ref{missing}"))
        await_error("unresolved reference 'missing'", process)
        assert fetch() == "1.1 Updated installation"
        home.write_text(original)
        source.write_text(
            source.read_text().replace("Updated installation", "Final installation")
        )
        await_value("1.1 Final installation", process, log)

        renamed = source.rename(source.with_name("renamed.md"))
        await_error("navigation pages are missing: guide/install.md", process)
        assert status("guide/install/") == 200
        config = portable_project.read_text()
        portable_project.write_text(config.replace("guide/install.md", "guide/renamed.md"))
        renamed.write_text(renamed.read_text().replace("Final installation", "Renamed guide"))
        await_value("1.1 Renamed guide", process, log)
        assert status("guide/renamed/") == 200
        assert status("guide/install/") == 404

        renamed.unlink()
        await_error("navigation pages are missing: guide/renamed.md", process)
        assert status("guide/renamed/") == 200
        portable_project.write_text(config.replace('{Guide = "guide/install.md"}, ', ""))
        home.write_text(original.replace("{installation}", "{home}"))
        await_value("Home", process, log)
        assert status("guide/renamed/") == 404
    assert not (root / ".pdk/portable/lock").exists()
    # The same original project can immediately be served through the other path.
    monkeypatch.setenv("PYTHONPATH", normal_path)
    with _live_preview(portable_project, address, log, portable=False) as process:
        await_value("Home", process, log)
    port = int(address.rsplit(":", 1)[1])
    with pytest.raises(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.5):
        pytest.fail("The ordinary preview is still listening after shutdown")


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="requires real Pandoc citeproc")
def test_live_preview_rebuilds_for_csl_only_edit(
    portable_project: Path, preview_address: str
) -> None:
    root = portable_project.parent
    source = root / "docs/index.md"
    bibliography = root / "references.bib"
    style = root / "preview.csl"
    style.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0" class="in-text">
  <info>
    <title>Portable preview test</title>
    <id>https://example.test/csl/portable-preview</id>
    <updated>2026-01-01T00:00:00+00:00</updated>
  </info>
  <macro name="titled">
    <text variable="title" prefix="Before: "/>
  </macro>
  <citation>
    <layout prefix="(" suffix=")"><text macro="titled"/></layout>
  </citation>
  <bibliography>
    <layout><text macro="titled"/></layout>
  </bibliography>
</style>
""",
        encoding="utf-8",
    )
    with portable_project.open("a", encoding="utf-8") as config:
        config.write('\n[project.markdown_extensions."prodockit.bibliography"]\n')
        config.write('csl_style = "preview.csl"\n')
    with source.open("a", encoding="utf-8") as page:
        page.write("\nSee \\cite{guide}.\n\n\\pagebibliography\n")
    bibliography.write_text(
        "@book{guide, title={Guide}, author={Doe, Jane}, year={2025}}\n", encoding="utf-8"
    )
    unchanged = {path: path.read_bytes() for path in (source, bibliography, portable_project)}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    log = root / "preview.log"
    pandoc = shutil.which("pandoc")
    assert pandoc is not None

    def matches(label: str) -> bool:
        with opener.open(f"http://{preview_address}/", timeout=0.5) as response:
            soup = BeautifulSoup(response.read(), "html.parser")
        citation = soup.select_one(".prodockit-bib-cite")
        entry = soup.select_one("#ref-guide.csl-entry")
        return (
            citation is not None and citation.get_text(strip=True) == f"({label}: Guide)"
            and entry is not None and f"{label}: Guide" in entry.get_text()
        )

    with _live_preview(portable_project, preview_address, log, pandoc=pandoc) as process:
        _await_preview(process, log, "the original citation style", lambda: matches("Before"))
        style.write_text(
            style.read_text(encoding="utf-8").replace("Before: ", "After: "), encoding="utf-8"
        )
        _await_preview(process, log, "the updated citation style", lambda: matches("After"))
    assert {path: path.read_bytes() for path in unchanged} == unchanged


def test_live_preview_rebuilds_for_image_dimension_change(
    portable_project: Path, preview_address: str
) -> None:
    root = portable_project.parent
    source = root / "docs/guide/install.md"
    image_path = root / "docs/assets/map.png"
    unchanged = {path: path.read_bytes() for path in (source, portable_project)}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base_url = f"http://{preview_address}"
    log = root / "preview.log"

    def matches(size: tuple[int, int], hotspot_size: tuple[int, int]) -> bool:
        with opener.open(f"{base_url}/guide/install/", timeout=0.5) as response:
            soup = BeautifulSoup(response.read(), "html.parser")
        image = soup.select_one("figure.pdk-hotspots img")
        hotspot = soup.select_one('.pdk-hotspots-region[aria-label="Installation"]')
        if image is None or hotspot is None:
            return False
        if (image["width"], image["height"]) != tuple(map(str, size)):
            return False
        width, height = hotspot_size
        if hotspot["style"] != f"left:0.0000000000%;top:0.0000000000%;width:{width:.10f}%;height:{height:.10f}%":
            return False
        with (
            opener.open(f"{base_url}/assets/map.png", timeout=0.5) as response,
            Image.open(BytesIO(response.read())) as rendered_image,
        ):
            return rendered_image.size == size

    with _live_preview(portable_project, preview_address, log) as process:
        _await_preview(
            process, log, "the original image and hotspot", lambda: matches((200, 100), (50, 50))
        )
        Image.new("RGB", (400, 250)).save(image_path)
        _await_preview(
            process, log, "the resized image and hotspot", lambda: matches((400, 250), (25, 20))
        )
    assert {path: path.read_bytes() for path in unchanged} == unchanged
