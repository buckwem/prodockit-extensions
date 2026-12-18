# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""One-call PDF build: wires up html/lua/css into a real `pandoc` +
WeasyPrint invocation and writes a finished PDF file.

The rest of `prodockit.pdf` (`html.py`/`lua.py`/`css.py`/`icons.py`/
`mermaid.py`) is a set of focused building blocks you can call individually
if you need to change how they fit together. `build_pdf()` here is the
convenience path: hand it your already-rendered pages and where you want
the PDF written, and it does the rest - fixing up each page's HTML,
generating the Lua filter and CSS, concatenating everything, and running
`pandoc`/WeasyPrint.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from prodockit.pdf.css import build_css, build_structural_guard_css
from prodockit.pdf.html import (
    build_fragment_anchor_map,
    build_page_anchor_map,
    fix_up_page_html,
)
from prodockit.pdf.index import (
    INDEX_CONTENT_ID,
    INDEX_TITLE_CLASS,
    build_index_entries,
    extract_term_pages,
    mark_index_terms,
    render_index_content,
)
from prodockit.pdf.lua import build_lua_filter
from prodockit.sync_repo import detect_remote_default_branch


@dataclass
class Page:
    """One page to include in the PDF.

    `html` is this page's content already rendered to HTML by your own
    documented site build - not yet fixed up for Pandoc; `build_pdf()` applies
    `prodockit.pdf.html.fix_up_page_html()` to it internally. `docs_rel_path`
    is this page's path relative to your docs directory (e.g.
    `"starthere/installtooling.md"`), used to resolve this page's own
    relative links/images and to generate its in-document anchor.
    `recto_title`, if given, overrides the running header's auto-detected
    chapter title from the next page onward (this page itself still shows
    the heading's own full title) - see `fix_up_page_html()`'s own
    docstring. `revision_date` supplies the page's running “Updated on” PDF
    footer; it remains current across every output page in this source
    section until the next source page replaces it.
    """

    docs_rel_path: str
    html: str
    is_index: bool = False
    is_appendix: bool = False
    recto_title: str | None = None
    revision_date: str | None = None


class PdfBuildError(RuntimeError):
    """Raised when the underlying `pandoc` invocation fails. `stderr` (if
    captured) and `returncode` are attached for a caller that wants to
    inspect or log the failure, rather than just the formatted message."""

    def __init__(
        self, message: str, *, returncode: int | None = None, stderr: str | None = None
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class _RendererMarkup(HTMLParser):
    """Find active renderer elements, ignoring comments and quoted markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.mermaid = False
        self.maths = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = set((dict(attrs).get("class") or "").split())
        if tag == "pre" and "mermaid" in classes:
            self.mermaid = True
        elif tag in {"div", "span"} and "arithmatex" in classes:
            self.maths = True


@dataclass(frozen=True)
class RendererRequirements:
    """Optional renderers required by the active HTML in a PDF build."""

    mermaid: bool = False
    maths: bool = False


def detect_renderer_requirements(pages: Sequence[Page]) -> RendererRequirements:
    """Inspect built HTML without importing, probing, or starting a renderer.

    Parsing active elements rather than searching strings avoids enabling a
    renderer for documentation examples, escaped markup, or HTML comments.
    This is the shared decision point for both high-level lazy construction
    and the lower-level missing-renderer warnings.
    """
    mermaid = False
    maths = False
    for page in pages:
        markup = _RendererMarkup()
        markup.feed(page.html)
        mermaid = mermaid or markup.mermaid
        maths = maths or markup.maths
        if mermaid and maths:
            break
    return RendererRequirements(mermaid=mermaid, maths=maths)


def _warn_about_unrendered_content(
    pages: Sequence[Page],
    *,
    render_mermaid: Callable[[str], str | None] | None,
    mathjax_available: bool,
) -> list[str]:
    """Warns when the document contains Mermaid diagrams or TeX maths but
    the renderer needed to turn them into static images wasn't found, and
    returns the warnings printed (for tests, and for a caller that wants to
    log them itself).

    The lower-level API permits callers to omit either renderer, which leaves
    the matching content untouched. The supported high-level PDF command
    supplies a Mermaid renderer whenever active Mermaid markup is present,
    and that renderer raises if any required diagram fails. Maths retains the
    warning fallback. This helper makes either omitted dependency visible.
    """
    warnings = []
    requirements = (
        detect_renderer_requirements(pages)
        if render_mermaid is None or not mathjax_available
        else RendererRequirements()
    )
    if render_mermaid is None and requirements.mermaid:
        warnings.append(
            "⚠️  This document contains Mermaid diagrams, but no renderer callback "
            "was supplied - they will appear in the PDF as raw diagram source "
            "instead of rendered images. Use the high-level PDF command or supply "
            "`render_mermaid` to `build_pdf()`."
        )
    if not mathjax_available and requirements.maths:
        warnings.append(
            "⚠️  This document contains TeX maths, but no `tex2svg` script was "
            "found - formulas will appear in the PDF as raw LaTeX instead of "
            "rendered images. Build with `pdk pdf` or supply "
            "`tex2svg_script` and `node_executable` to `build_pdf()`."
        )
    for warning in warnings:
        print(warning)
    return warnings


#: Told the stage number, how many there are, and what it is doing.
StageReporter = Callable[[int, int, str], None]


def _stage_titles(include_index: bool) -> list[str]:
    """What this build will do, in order, so a stage can say "3 of 6".

    The index costs two extra stages: the page numbers an index needs do
    not exist until the document has been laid out, so the whole thing is
    built once, read, and built again (prodockit-extensions#375).

    Every title here must name work that follows it. A trailing stage for
    the rotation #469 removed outlived it, announced immediately before
    the cleanup with nothing in between, so every build reported one
    stage more than it ran (prodockit-extensions#482).
    """
    titles = ["Preparing pages", "Assembling the document", "Building the PDF"]
    if include_index:
        titles += ["Collecting index entries", "Rebuilding with page numbers"]
    return titles


def build_pdf(
    pages: list[Page],
    output_path: str,
    *,
    docs_dir: str = "docs",
    project_root: str = ".",
    source_page_paths: list[str] | None = None,
    extra_css: str = "",
    repo_url: str = "",
    admonition_icon_config: dict[str, Any] | None = None,
    icon_registry: dict[str, str] | None = None,
    render_mermaid: Callable[[str], str | None] | None = None,
    main_font: str = "Inter",
    mono_font: str = "JetBrains Mono",
    copyright_text: str = "",
    site_name: str = "",
    page_size: str = "A4",
    margin_top: str = "2cm",
    margin_right: str = "2cm",
    # Deeper than the other three so a multi-line running footer is not
    # cropped by a printer's unprintable edge - see prodockit.pdf.css's own
    # margin_bottom for the measurement behind it.
    margin_bottom: str = "2.5cm",
    margin_left: str = "2cm",
    double_sided: bool = False,
    margin_inner: str = "2cm",
    margin_outer: str = "2cm",
    header_footer_font_size: str = "10pt",
    header_footer_color: str = "#555555",
    header_footer_divider_color: str = "#e2e8f0",
    reference_style_global: bool = False,
    reference_spacing_european: str = "-0.8em",
    reference_indent_global: str = "1.27cm",
    reference_spacing_global: str = "2em",
    heading_numbering_enabled: bool = True,
    mathjax_available: bool = False,
    math_dir: str | None = None,
    tex2svg_script: str = "",
    mathjax_runtime: str = "",
    node_executable: str = "node",
    include_table_of_contents: bool = True,
    table_of_contents_title: str = "Table of Contents",
    include_index: bool = False,
    index_title: str = "Index",
    pandoc_executable: str = "pandoc",
    weasyprint_executable: str = "weasyprint",
    font_face_css: str = "",
    work_dir: str | None = None,
    keep_work_dir: bool = False,
    pandoc_timeout: int | None = 1800,
    on_stage: StageReporter | None = None,
) -> None:
    """Builds a complete PDF from `pages` and writes it to `output_path`
    (e.g. `"dist/report.pdf"`, `"build/output/handbook.pdf"` - any path,
    absolute or relative; parent directories are not created for you).

    Raises `PdfBuildError` if the underlying `pandoc` invocation fails
    (``pandoc_executable`` and ``weasyprint_executable`` name the selected
    absolute CLIs; their defaults retain the library API's PATH behaviour).

    **Content**

    `docs_dir` is your project's docs root (used to resolve each page's own
    relative image/link references - see `prodockit.pdf.html.fix_up_page_html`).
    `project_root` is the repository base for file URLs; `source_page_paths`
    lists all navigation sources, including pages omitted from this PDF.
    `extra_css` is your own website stylesheet's content (e.g. your theme
    CSS plus any custom stylesheet), concatenated *before* the CSS this
    function generates, so its own `!important` rules can still override a
    website-only style that doesn't make sense in a paginated PDF. `repo_url`,
    `admonition_icon_config`, `icon_registry`, and `render_mermaid` are
    passed straight through to `fix_up_page_html()` for every page - see its
    own docs for what each does.

    **Typography and layout**

    `main_font`/`mono_font` are font family names. ``font_face_css`` can bind
    those names to prepared project-local files without host installation.
    `page_size` is any WeasyPrint-supported CSS page size (`"A4"`,
    `"Letter"`, ...). `margin_*`/`header_footer_*` are CSS length/colour
    values for the page margins and running header/footer. `site_name`
    appears in the running header as plain text. `copyright_text` appears in
    the running footer too, but - unlike `site_name` - as a real HTML
    fragment (matching Zensical's own website-side `copyright` setting,
    which already accepts one): a real `<a href="...">` link inside it
    renders as a real, clickable link in the PDF, not escaped/flattened to
    plain text. Written once into the document as a real (CSS `position:
    running()`) element rather than a generated CSS `content: "..."` string
    - see `prodockit.pdf.css`'s own module docstring for why, and use a real
    `<br>` for a forced line break (no more `\\A ` CSS-escape trick - that
    only ever worked for a plain string, not real markup). Shown on every
    page except the cover page (`@page :first` always suppresses it),
    regardless of where in the document this element itself physically
    sits. `reference_style_global` and its `reference_*` spacing values
    control `.reference`/`.acronym`/`.glossary` paragraph spacing - see
    `prodockit.pdf.css.build_css` for what each style looks like.

    `double_sided` (default off) switches the whole document to a duplex-
    printing layout: header/footer content mirrors between left-hand
    (verso) and right-hand (recto) pages (the chapter title stays on the
    outer, fore-edge corner; `site_name` on the inner, spine-side corner),
    `margin_inner`/`margin_outer` replace `margin_left`/`margin_right`
    (swapping which physical side each applies to depending on verso/
    recto), every new numbered heading starts on its own recto page (a
    blank page is inserted if needed - see `prodockit.pdf.css`'s own module
    docstring for why this is plain CSS, not something computed here).
    Off by default: everything
    above is unchanged from a single-sided build.

    **Numbering and math**

    `heading_numbering_enabled` turns chapter/appendix numbering on
    headings and captions on or off entirely. `mathjax_available`/
    `math_dir`/`tex2svg_script`/`mathjax_runtime` enable TeX math
    pre-rendering - see
    `prodockit.pdf.lua.build_lua_filter` for what each does; leave
    `mathjax_available` False if your content has no math or you haven't
    set up a local MathJax/`tex2svg` install.

    **Table of contents**

    `include_table_of_contents` (default on) inserts an auto-generated
    Table of Contents, right after your first page if it's `is_index=True`,
    or at the very start otherwise - a page break always follows it, so
    your first real chapter still starts on its own page.
    `table_of_contents_title` is that page's own heading text.

    **Back-of-book index**

    `include_index` (default off) generates a traditional back-of-book
    index - an alphabetised list of terms with the page number(s) they
    appear on - from every `\\index{Term}` marker (see `prodockit.index`)
    anywhere in your own content, and appends it (as its own
    `index_title`-headed page) at the
    very end of the document, after everything else. PDF-only by nature -
    there's no equivalent on a live website, where readers use browser/
    Ctrl-F search instead - see `prodockit.pdf.index`'s own module
    docstring for why this needs (and is the only feature in this package
    that needs) a genuine two-pass build: an index term's own page number
    can only be known after WeasyPrint has already laid the PDF out once.
    Requires the PDF-prepared `pymupdf` dependency - only imported (and so
    only required) if `include_index` is actually on. A no-op, single-pass build as before
    if no page anywhere uses the `.index` marker at all, even with
    `include_index` on.

    **Sideways tables**

    Wrap anything in `<div class="landscape-page">` to give it its own
    landscape page(s) - a wide table, a diagram, a chart. Content longer
    than one page carries on across further landscape pages, a table
    repeating its heading row exactly as it would anywhere else. See
    `prodockit.pdf.css`'s own module docstring for why this isn't a CSS
    `transform`.

    **Working files**

    `pandoc` needs a few intermediate files on disk (the concatenated HTML,
    the generated Lua filter, the compiled CSS) - written under `work_dir`
    if given, or a fresh temporary directory otherwise. `keep_work_dir`
    leaves those files in place afterwards (only meaningful with an explicit
    `work_dir` - a temporary directory is always cleaned up regardless, and
    can't usefully be inspected afterwards) - handy for debugging exactly
    what Pandoc/WeasyPrint received, e.g. when the generated PDF looks wrong
    but the build didn't fail outright.

    `pandoc_timeout` (default 1800 seconds/30 minutes - generous for any
    real document, however large) bounds each `pandoc`/WeasyPrint
    invocation, raising `PdfBuildError` instead of hanging indefinitely
    on a pathological CSS layout or similar. Pass `None` to disable the
    timeout entirely for an exceptionally large build that genuinely
    needs longer.
    """
    titles = _stage_titles(include_index)
    stage_number = 0

    def announce(title: str) -> None:
        """One line per stage, or silence when nobody asked."""
        nonlocal stage_number
        stage_number += 1
        if on_stage is not None:
            on_stage(stage_number, len(titles), title)

    use_temp_dir = work_dir is None
    resolved_work_dir: str = (
        tempfile.mkdtemp(prefix="prodockit-pdf-") if work_dir is None else work_dir
    )
    os.makedirs(resolved_work_dir, exist_ok=True)

    try:
        # Before anything else, so the warning is visible at the top of the
        # build output rather than buried under Pandoc/WeasyPrint chatter.
        _warn_about_unrendered_content(
            pages, render_mermaid=render_mermaid, mathjax_available=mathjax_available
        )

        announce(titles[0])
        page_anchor_map = build_page_anchor_map([page.docs_rel_path for page in pages])
        fragment_anchor_map = build_fragment_anchor_map(
            [(page.docs_rel_path, page.html) for page in pages], page_anchor_map
        )

        # Every appendix page's letter, assigned here once by position in
        # `pages` - the same page-based rule the website's own lettering uses
        # (prodockit._zensical.prescan_headings: a page marked is_appendix
        # takes the next letter, whatever headings it happens to contain).
        # Stamped onto each page's own heading by fix_up_page_html() for the
        # Lua filter's Header() to read back, rather than left to Lua to
        # count for itself - an appendix page contributing no numbered h1
        # gave Lua nothing to count, silently shifting every later appendix
        # one letter out of step with the website (issue #104).
        appendix_letters = {}
        for index, appendix_page in enumerate(page for page in pages if page.is_appendix):
            appendix_letters[appendix_page.docs_rel_path] = chr(ord("A") + index)

        repo_url_lower = repo_url.lower()
        repo_branch = (
            detect_remote_default_branch(repo_url, cwd=project_root)
            if "github.com" in repo_url_lower or "gitlab" in repo_url_lower
            else "main"
        )

        fixed_html_parts = []
        for page in pages:
            fixed_html_parts.append(
                fix_up_page_html(
                    page.html,
                    current_docs_rel_path=page.docs_rel_path,
                    docs_dir=docs_dir,
                    project_root=project_root,
                    source_page_paths=source_page_paths,
                    page_anchor_map=page_anchor_map,
                    fragment_anchor_map=fragment_anchor_map,
                    is_index=page.is_index,
                    is_appendix=page.is_appendix,
                    appendix_letter=appendix_letters.get(page.docs_rel_path, ""),
                    recto_title=page.recto_title,
                    revision_date=page.revision_date,
                    repo_url=repo_url,
                    repo_branch=repo_branch,
                    admonition_icon_config=admonition_icon_config,
                    icon_registry=icon_registry,
                    render_mermaid=render_mermaid,
                )
            )

        if include_table_of_contents:
            # A Lua filter's own Pandoc() handler (see prodockit.pdf.lua)
            # inserts the real, auto-generated Table of Contents right
            # after a heading literally titled `table_of_contents_title` -
            # this is that heading, unnumbered/unlisted like a cover page's
            # own heading, with a page break after it so the first real
            # chapter still starts on its own page. Raw HTML, not run
            # through fix_up_page_html() - it's not a real page with its
            # own links/images/anchor to fix up.
            toc_trigger_html = (
                f'<h1 class="unnumbered unlisted">{table_of_contents_title}</h1>'
                '<div class="page-break"></div>'
            )
            insert_at = 1 if pages and pages[0].is_index else 0
            fixed_html_parts.insert(insert_at, toc_trigger_html)

        body_html = "\n\n".join(fixed_html_parts)

        # See prodockit.pdf.index's own module docstring for why this needs
        # a real two-pass build - a marker's own page number can only be
        # known once WeasyPrint has already laid the whole document out.
        # index_terms stays empty (no second pass at all) if include_index
        # is on but nothing anywhere actually used the \index{Term} marker -
        # nothing to index, so no reason to pay for a second pandoc/
        # WeasyPrint invocation.
        index_terms: list[str] = []
        index_code_flags: list[bool] = []
        if include_index:
            body_html, index_terms, index_code_flags = mark_index_terms(body_html)
            if index_terms:
                # Always last, after every real page (including any
                # appendices) - the standard back-of-book position, and
                # the only one where this section's own content growing
                # or shrinking can't retroactively shift the page numbers
                # already recorded for every earlier marker.
                # `unnumbered` but deliberately *not* `unlisted`: an index
                # is a section of the document a reader looks for, so it
                # belongs in the Table of Contents even though it takes no
                # chapter number (prodockit-extensions#141).
                #
                # `unlisted` is what Pandoc's own
                # `pandoc.structure.table_of_contents()` honours - the Lua
                # filter builds the contents from it - so carrying that
                # class was what kept the index out. The Table of Contents
                # heading above keeps it, since a contents listing itself is
                # noise, and so do the index's own A/B/C letter headings
                # (see prodockit.pdf.index.render_index_content), which
                # would otherwise fill the contents with single letters.
                #
                # INDEX_TITLE_CLASS is separate again: `unnumbered` is also
                # what stops a heading feeding the running header's
                # chapter-title string, so without a hook of its own the
                # previous chapter's title would stand in the header across
                # every index page (see prodockit.pdf.css's own rule).
                # The index title is an h1, so the renderer's h1 rule already
                # starts it on a new page (or a recto page in double-sided
                # output). An additional .page-break here creates an empty
                # page immediately before the index.
                body_html += (
                    '<div class="prodockit-revision-date"></div>'
                    f'<h1 class="unnumbered {INDEX_TITLE_CLASS}">{index_title}</h1>'
                    f'<div id="{INDEX_CONTENT_ID}"></div>'
                )

        concatenated_html_path = os.path.join(resolved_work_dir, "_prodockit_pdf_compiled.html")

        # A real DOM element, not a generated CSS content string - see
        # prodockit.pdf.css's own module docstring for why (real <a href>
        # links inside copyright_text survive this way). Written once, near
        # the very top of the document rather than per-page: CSS Paged
        # Media's position: running() only needs one occurrence to become
        # "current" for every following page's @bottom-left/@bottom-right
        # box (confirmed directly) - the same way a string-set value stays
        # current until the next one overrides it.
        copyright_html = (
            f'<div class="prodockit-pdf-copyright">{copyright_text}</div>' if copyright_text else ""
        )

        def write_concatenated_html(body: str) -> None:
            with open(concatenated_html_path, "w", encoding="utf-8") as f:
                f.write('<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>\n')
                f.write(copyright_html)
                f.write(body)
                f.write("\n</body></html>")

        announce(titles[1])
        write_concatenated_html(body_html)

        lua_filter_path = os.path.join(resolved_work_dir, "_prodockit_pdf_filter.lua")
        with open(lua_filter_path, "w", encoding="utf-8") as f:
            f.write(
                build_lua_filter(
                    heading_numbering_enabled=heading_numbering_enabled,
                    mathjax_available=mathjax_available,
                    math_dir=math_dir or resolved_work_dir,
                    tex2svg_script=tex2svg_script,
                    mathjax_runtime=mathjax_runtime,
                    node_executable=node_executable,
                )
            )

        css = build_css(
            main_font=main_font,
            mono_font=mono_font,
            site_name=site_name,
            page_size=page_size,
            margin_top=margin_top,
            margin_right=margin_right,
            margin_bottom=margin_bottom,
            margin_left=margin_left,
            double_sided=double_sided,
            margin_inner=margin_inner,
            margin_outer=margin_outer,
            header_footer_font_size=header_footer_font_size,
            header_footer_color=header_footer_color,
            header_footer_divider_color=header_footer_divider_color,
            reference_style_global=reference_style_global,
            reference_spacing_european=reference_spacing_european,
            reference_indent_global=reference_indent_global,
            reference_spacing_global=reference_spacing_global,
        )
        compiled_css_path = os.path.join(resolved_work_dir, "_prodockit_pdf_compiled.css")
        with open(compiled_css_path, "w", encoding="utf-8") as f:
            # Renderer foundations come first. Project styles follow so
            # extra.css can customise both outputs and print.css can override
            # PDF presentation at equal specificity. The final guard protects
            # only the page canvas and removes website chrome.
            f.write(
                font_face_css
                + "\n\n"
                + css
                + "\n\n"
                + extra_css
                + "\n\n"
                + build_structural_guard_css()
            )

        cmd = [
            pandoc_executable,
            concatenated_html_path,
            "-o",
            output_path,
            f"--pdf-engine={weasyprint_executable}",
            # Do not silence WeasyPrint: the quiet flag can leave failures
            # with only Pandoc's generic "Error producing PDF". Its output
            # is captured below, so successful builds remain quiet.
            "--mathjax",
            # `pagetitle` sets the generated PDF's Title metadata without
            # creating Pandoc's visible title block. Without it, Pandoc falls
            # back to the internal `_prodockit_pdf_compiled` input filename.
            "--metadata",
            f"pagetitle={site_name}",
            # Pandoc's HTML writer hard-wraps its output text at ~72 columns
            # by default, inserting newlines *inside* elements. Those are
            # insignificant whitespace in HTML, but WeasyPrint's
            # float: footnote width computation treats them as hard break
            # opportunities when sizing the footnote area, collapsing a
            # footnote's rendered text to roughly the longest source line
            # (~304pt) instead of the page's content width (~475pt) - see
            # the .pdf-footnote rule in prodockit.pdf.css. This only governs
            # newlines in the generated HTML source, never the engine's own
            # line breaking, so footnotes still wrap normally in the PDF.
            "--wrap=none",
            f"--lua-filter={lua_filter_path}",
            "-f",
            "html",
            "--resource-path=.",
            f"--resource-path={docs_dir}",
            # Pandoc writes this value into an HTML link. A Windows drive
            # path is parsed as a URL scheme by WeasyPrint.
            f"--css={Path(compiled_css_path).resolve().as_uri()}",
        ]

        def run_pandoc(pass_label: str) -> None:
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    # Windows tools can emit legacy-code-page diagnostics.
                    # Replace undecodable log bytes, not the exit status:
                    # renderer failures must still raise PdfBuildError below.
                    errors="replace",
                    timeout=pandoc_timeout,
                )
            except subprocess.TimeoutExpired as exc:
                raise PdfBuildError(
                    f"pandoc timed out after {pandoc_timeout}s building "
                    f"{output_path!r} ({pass_label})"
                ) from exc
            if result.returncode != 0:
                raise PdfBuildError(
                    f"pandoc exited with status {result.returncode} "
                    f"building {output_path!r} ({pass_label})",
                    returncode=result.returncode,
                    stderr=result.stderr,
                )

        announce(titles[2])
        run_pandoc("first pass" if index_terms else "only pass")

        if include_index:
            # Announced whether or not anything was marked: the stage
            # count was fixed before the pages were read, and a run that
            # asked for an index and found nothing is worth saying so.
            announce(titles[3])
        if index_terms:
            # output_path is this first pass's own finished PDF at this
            # point - exactly what extract_term_pages() needs to inspect.
            occurrence_pages = extract_term_pages(output_path, len(index_terms))
            entries = build_index_entries(index_terms, occurrence_pages, index_code_flags)
            index_content_html = render_index_content(entries)
            body_html = body_html.replace(
                f'<div id="{INDEX_CONTENT_ID}"></div>',
                f'<div id="{INDEX_CONTENT_ID}">{index_content_html}</div>',
            )
            write_concatenated_html(body_html)
            announce(titles[4])
            run_pandoc("second pass")
        elif include_index:
            announce(titles[4])
    finally:
        if use_temp_dir or not keep_work_dir:
            shutil.rmtree(resolved_work_dir, ignore_errors=True)
