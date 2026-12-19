---
icon: lucide/workflow
---

{{ pdk_heading_counter_reset(page) }}

# Portable rendering {: #portable-rendering }

Portable rendering removes Prodockit's dependency on an undocumented Zensical API for identifying the page being rendered. It is the default for Extensions, the Prodockit Template and the User Guide. The **Prodockit Markdown preprocessor** resolves cross-references and establishes heading and caption numbering for both the website and the PDF. Zensical renders the prepared Markdown into website HTML, which the existing PDF renderer then uses. Both workflows start from the same Markdown, configuration and styles.

## Why prepare the source first

Cross-page links, chapter and caption numbering, and other features that collect targets need to know which source page owns each heading or definition. In the ordinary path, the Markdown extension receives a renderer instance. Prodockit's adapter calls the undocumented `ContextPreprocessor.from_markdown(markdown).page.path` API to get the current source page path. The extensions use that path to select the page's chapter or appendix numbering and to resolve references as same-page anchors or relative links to other pages. A change to that API can affect links or numbering even when a build completes. See [Zensical coupling](zensical-coupling.md#coupling-remaining-api).

The Prodockit Markdown preprocessor reads page paths from the project and passes them explicitly to shared collection and numbering rules. It resolves affected features before calling Zensical through its public CLI. This limits the migration to features that need the private context and gives the project a way to qualify newer Markdown toolchains, including the planned Rust-based path. The prototype still uses the supported Zensical and Markdown toolchain. Compatibility with a future renderer requires separate qualification. The migration is tracked in [issue #1072](https://github.com/buckwem/prodockit-extensions/issues/1072).

## What changes for an author

The black concentric mark identifies a Prodockit component. Zensical's orange logo identifies its renderer. [Prodockit website logo](../assets/logo_black.png), [Zensical logo](https://github.com/zensical/docs/blob/master/docs/assets/zensical.svg).

### Ordinary workflow

\ref{fig-portable-ordinary-rendering} shows where Zensical invokes the extensions and where Prodockit reads the built site for PDF output.

![The pdk build or serve command calls Zensical, whose Markdown renderer invokes the Prodockit Markdown extensions. The extensions use an undocumented Zensical API to obtain the current source page path for cross-references and numbering. The PDF pipeline reads the website HTML.](../assets/diagrams/portable-ordinary-rendering.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-ordinary-rendering}

The ordinary build, preview and PDF workflow
///

Run `pdk build --clean --strict` before `pdk pdf`, or use `pdk serve` for a live website preview. `pdk build` and `pdk serve` call Zensical, whose Markdown renderer invokes the configured Prodockit extensions as it renders each page. The PDF command reads the completed site from the configured site directory.

### Portable workflow

\ref{fig-portable-opt-in-rendering} shows the Prodockit Markdown preprocessor running before the Zensical build and passing captured inputs directly to the PDF pipeline.

![The Prodockit build outline encloses the Markdown preprocessor and Zensical. The preprocessor resolves cross-references and numbering, then Prodockit calls Zensical through its public CLI as an external renderer. Solid and dashed arrows show the website HTML and the captured inputs that reach the PDF pipeline.](../assets/diagrams/portable-opt-in-rendering.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-opt-in-rendering}

The portable website and PDF workflow
///

In ordinary mode, Zensical invokes the Prodockit Markdown extensions inside its renderer. In portable mode, the dotted outline groups the first two stages that Prodockit orchestrates. **1 Prodockit Markdown preprocessor** resolves cross-references and numbering, then writes the prepared generation. Prodockit calls **2 Zensical** through its public CLI to render that Markdown. Prodockit validates the resulting website and writes a build receipt.

**3 PDF pipeline** uses two hand-offs. The solid arrow carries the validated website HTML and its build receipt from stage 2. The dashed arrow carries the manifest and captured inputs from stage 1 directly to the PDF pipeline. The PDF pipeline reads those files directly from the generation. The website HTML supplies the resolved cross-reference links and numbering.

Install the optional dependencies with `pip install 'prodockit[portable]'` alongside the project's normal renderers. Pass `--portable` or `-p` before each command that should use portable mode.

```bash
pdk -p build --clean --strict
pdk -p pdf --manifest /path/from/build/manifest.json
```

Use the manifest path printed by the build. The website and PDF are written under the selected generation inside `.pdk/portable/`. In a Pages workflow, use the reported website directory as the site artefact. If the deployment offers the generated PDF as a website download, copy it from the generation's `pdf/` directory into the deployment artefact.

For a project that uses the Pandoc bibliography extension, pass `--pandoc /path/to/pandoc` to the portable build or preview command.

For projects with `project.extra.pdk_build_mode = "portable"` and the
`prodockit[portable]` extra installed, use the unflagged commands.

```sh
pdk build --clean --strict
pdk pdf
pdk serve
```

Prodockit prepares managed Pandoc when the site uses a bibliography. A
successful build publishes its validated site to `site_dir`, and `pdk pdf`
uses that build's receipt to select the generation. The default PDF appears
in the published site alongside its HTML. A configured output outside
`docs_dir` is written to the configured path. Run `pdk build` again after
changing build inputs.

Use `pdk --ordinary build`, `pdk --ordinary pdf` and
`pdk --ordinary serve` to select the ordinary path. Projects without the
setting use that path by default. The explicit `-p` commands above retain a
separate generation for inspection and scripting. The preview supervisor
watches the original files and prepares a new generation when inputs change.

### Includes, macros and page selection

\ref{tab-portable-config-support} shows which source and configuration features can be used with portable mode. Use ordinary mode for projects that rely on the other forms.

| Feature | Supported in portable mode | Limits |
| --- | --- | --- |
| PyMdown Snippets (`pymdownx.snippets`) | A quoted, project-relative whole-file include such as `--8<-- "legal/LICENCE.txt"` inside a top-level code fence. The file must be a regular local UTF-8 file inside the project. Preparation captures it and PyMdown expands it as literal code. | Prose includes, line or section selections, remote or external files, symlinks, and includes containing another include or fence are outside the supported form. The snippet base path stays at the project root, with path restrictions enabled. Other render-time Markdown inclusion mechanisms are outside the qualified scope. |
| Prodockit macros in `zensical.extensions.macros` | A local macro module that re-exports the standard Prodockit `define_env` hook. Supported forms include standalone heading-counter and presentation calls, the qualified release and cover substitutions, and raw blocks that protect literal examples. | Custom Python macro initialisation and arbitrary template output are unsupported. Template loops and Jinja includes can change the source before numbering and are rejected. |
| Macro conditionals | `if`, `elif` and `else` branches selected from captured project extras, page front matter, declarative branding values or supported release and cover values, including `git.short_tag`. | Conditions that require renderer-only variables, function calls or filters are unsupported. Conditions using `include_yaml` or running with `render_macros = false` are rejected. |
| Drafts and exclusions | Source pages under `docs_dir` may be omitted from explicit `nav`. They still build and can be reached by ordinary Markdown links and search. Their numbering starts per document, even when listed chapters use continuous numbering. | Portable preparation rejects non-empty `draft_docs`, `exclude_docs` and `not_in_nav` settings. Omitting a page from `nav` only removes its navigation entry. |
| Heading IDs | Explicit IDs and automatic IDs with the default Markdown slug rules. Accented text such as **Café guide** generates `cafe-guide`. Repeated automatic IDs on one page receive suffixes such as `_1`. | Portable preparation rejects a configured `toc.slugify` or a non-default `toc.separator`. Use ordinary mode for those settings. If an ID collides across pages, give the headings distinct explicit IDs before using portable mode. |
/// table-caption | <
    attrs: {id: tab-portable-config-support}

Portable support for includes, macros and page selection
///

## Portable rendering in detail {: #how-the-prodockit-markdown-preprocessor-works }

\ref{fig-portable-rendering-architecture} expands the same three stages. The numbers and labels below match the boxes in the diagram.

![Prodockit captures the project, resolves cross-page semantics, and writes a prepared generation. Zensical builds the candidate. Validation records a receipt before the website is used for preview or PDF rendering. On a failed preview update the previous generation remains available.](../assets/diagrams/portable-rendering-architecture.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-rendering-architecture}

The portable workflow with the same stage positions and arrows as the overview
///

### 1 Prodockit Markdown preprocessor

**1a Capture inputs.** `portable.project` and `portable.inputs` read the original page paths, navigation, configuration, Markdown, assets and supported dependencies. The captured inputs include supported cover values such as the template release, repository URL and word count. A workspace lock prevents other portable operations from writing to the project workspace at the same time.

**1b Compile source.** `portable.compiler` and `prodockit.semantics` collect page identities and targets, calculate heading and caption numbering, and resolve cross-references. The compiler applies the transformations needed by the features that used the private page context.

The preprocessor has to recognise raw HTML boundaries to decide where those transformations apply. For example, it preserves literal examples inside balanced `<pre>` or `<code>` elements in a raw HTML block, then resumes scanning the Markdown after the block. HTML that enables Markdown with a `markdown` attribute can have different rules. Where affected syntax occurs and the preprocessor cannot establish the boundary safely, it reports the source location.

The same applies to PyMdown's slash-delimited blocks. In a supported block such as `/// steps` with a nested `//// step`, the preprocessor must match each opener and closer at the right nesting level and account for indentation. A numbered item can contain a tab or admonition, with an active reference beside a fenced example that must stay literal. Caption blocks also need to remain attached to the right table or image. Zensical still renders these constructs in stage 2a.

**1c Write a generation.** Prodockit saves the prepared Markdown and configuration, source maps, captured inputs and manifest. Source maps connect transformed spans to the original files. The manifest records fingerprints used to detect changes. The dashed arrow to stage 3 shows the direct hand-off of the manifest and captured configuration, page metadata and assets.

### 2 Zensical

**2a Render the prepared site.** Prodockit calls Zensical through its public CLI. Zensical builds the website from the prepared Markdown, applying its native layout, styles and supported Markdown features.

**2b Prodockit validates the site.** Prodockit checks the prepared generation and the rendered HTML, including expected headings, captions, anchors and links. It writes a build receipt with the generation identity and the site fingerprint. The validated HTML and receipt are the website output shown above this stage.

### 3 PDF pipeline

**3a Verify the selected build.** The portable PDF command selects the generation from the supplied manifest. Prodockit checks that the build receipt belongs to that generation, that the site matches its fingerprint and that the project's inputs are still current.

**3b Render the PDF.** The existing PDF pipeline reads the validated HTML and the captured configuration, page metadata and assets. Prodockit rechecks the generation before publishing the PDF under that generation's `pdf/` directory.

### Preview supervisor

With `pdk -p serve`, the preview supervisor watches the authored project and triggers stages 1 and 2 again when inputs change. The new generation becomes active after the candidate server responds. If the build fails, the previous preview stays active. If the candidate server fails to start, the supervisor attempts to restart the previous preview.

### What changes in the prepared Markdown

\ref{fig-portable-markdown-transformation} shows **1b Compile source** within **1 Prodockit Markdown preprocessor**. Here, `setup.md` is the second numbered chapter in the navigation. The preprocessor records the heading's page, ID and chapter number, then writes an explicit `#install` ID and turns `\ref{install}` into a link labelled `2 Install`. In **2a Render the prepared site**, Zensical renders the prepared Markdown and turns `setup.md#install` into the website URL `setup/#install`. In **3b Render the PDF**, the PDF pipeline reads the resolved link from the website HTML.

![Before preparation, index.md refers to Install with a ref command and setup.md contains a plain Install heading. After preparation, both headings have explicit IDs and the reference is an HTML link to setup.md#install labelled 2 Install.](../assets/diagrams/portable-markdown-transformation.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-markdown-transformation}

A cross-page reference in authored Markdown and the prepared generation
///

### Prodockit extensions that use preparation

\ref{tab-portable-affected-extensions} lists the seven Prodockit extensions or formatters whose page-context-dependent work runs in the preprocessor when enabled.

| Extension or formatter | Work handled during preparation |
| --- | --- |
| `prodockit.headings` | Collects heading IDs and calculates chapter, appendix, heading and caption numbers from source paths and navigation. |
| `prodockit.refs` | Resolves `\ref` and `\autoref` to the correct page, anchor and label. |
| `prodockit.bibliography` | Runs Pandoc citeproc against captured bibliography and CSL files and resolves global and page-local citation links and backlinks. |
| `prodockit.glossary` | Collects glossary definitions and resolves `\gls` links. |
| `prodockit.citations` | Collects manual citation definitions and resolves `\citeref` links. |
| `prodockit.tables` | Checks table attributes against the authored file and line. Table formatting and parsed-table checks run during rendering. |
| `prodockit.image_hotspots` | Resolves the source-relative image, reads its dimensions and generates hotspot HTML. The prepared fence formatter inserts that HTML during rendering. |
/// table-caption | <
    attrs: {id: tab-portable-affected-extensions}

Prodockit extensions and formatters that use portable preparation
///

`prodockit.steps` and `prodockit.tree` keep their regular renderers. Preparation recognises their block boundaries and processes supported Prodockit syntax inside them. It also supplies numbering for supported figure and table captions rendered by PyMdown, and resolves supported Prodockit macro values that affect preparation, such as the heading-counter reset.

## Website build parity and resource use

Standard CI builds the Extensions, User Guide and Template sites with the candidate wheel in both modes. It uses the canonical GitHub Pages configurations with a test analytics ID and checks the canonical homepage URL and consent controls. It compares every generated file by path and bytes, including the HTML, navigation, search index and assets. The portable build receipt is the sole exception. The comparison ends at website rendering, before deployment-only steps. The installed-wheel PDF workflow checks PDF parity separately. Both modes use the same declarative branding settings while the pinned User Guide and Template revisions still carry their original Python branding helper.

### Before and after on macOS

The measurements compare ordinary and portable website builds from the same source snapshots with the same candidate wheel. Each value for time and memory is the median of three clean builds per mode, run sequentially with alternating order. The baseline used `pdk build --clean --strict`. The portable runs used `pdk -p build --clean --strict --pandoc PATH`, with the same prepared Pandoc used by the ordinary builds. Both commands pointed to the same canonical Pages configuration for each project.

The run used an eight-core Apple M3 with 24 GB of RAM, macOS 26.6.2, Python 3.14.8, Zensical 0.1.3 and Pandoc 3.10.1. Source revisions were `3a964b0` for Extensions, `b4e8bf6` for User Guide and `e5f09f8` for Template. The wheel included the image-hotspot block-boundary fix. Runtime preparation, dependency installation and PDF generation were outside the measured command.

\ref{tab-portable-build-resources} compares clean build times, memory and retained files for each site.

| Site | Elapsed time (s) | CPU time (s) | Peak resident memory (MiB) | Retained build files (MiB) | Website payload (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Extensions | 14.28 → 24.11 | 7.30 → 14.61 | 122.4 → 299.0 | 30.0 → 56.6 | 20.1 in both |
| User Guide | 4.44 → 7.53 | 1.83 → 3.20 | 96.5 → 256.8 | 10.7 → 25.5 | 8.9 in both |
| Template | 5.47 → 10.90 | 2.03 → 2.60 | 119.9 → 247.0 | 7.8 → 17.5 | 5.9 in both |
/// table-caption | <
    attrs: {id: tab-portable-build-resources}

Ordinary and portable website build resource use
///

The arrows read ordinary → portable. macOS `/usr/bin/time -l` reported elapsed time, user and system CPU time, and maximum resident set size. Disk figures sum logical file sizes. Ordinarily that is the website and its renderer cache. For portable mode it is one complete generation, including the website, prepared Markdown, captured inputs, renderer cache and manifest. Both figures exclude shared runtime caches. Retaining multiple portable generations increases disk use.

Portable builds took about 1.7 to 2.0 times as long in these measurements. The preprocessor first parses the source to locate and resolve the constructs it handles. Zensical then parses the prepared Markdown again to render the website. That extra parsing pass adds work alongside input capture, generation writes and site validation. The measurements time the whole build, so they cannot show how much of the increase came from parsing alone. Preview refresh and PDF times require separate measurements.

## Additional risks and controls

\ref{tab-portable-rendering-risks} lists the failure modes introduced by source preparation and the controls that limit their effects.

| Area | Risk added by the preprocessor | Control and remaining exposure |
| --- | --- | --- |
| Stability | The preprocessor and Zensical can interpret the same Markdown differently, particularly inside nested blocks, macros and plugin-generated content. Changes can affect link labels, numbering, search text and PDF pagination. | Prodockit refuses unsupported constructs and validates anchors and resolved links in the built site. Compare HTML, search and PDF output on the extensions, User Guide and Template projects. Coverage remains bounded by the specimens and real projects tested. |
| Resilience | An interrupted build can leave a workspace lock or old generations. A rapid edit or a change to a dependency can invalidate a prepared site or PDF request. | Candidate directories and fingerprints keep incomplete or stale output from becoming current. Preview can retain or restart the last working server. A failed restart can still interrupt preview, and abandoned generations use disk space. |
| Maintainability | Contributors maintain two build paths and must keep the preprocessor's interpretation of HTML boundaries, slash delimiters and indentation aligned with the renderer wherever a transformation depends on them. A Markdown, PyMdown or Zensical update can change those rules and require a preprocessor change. | Both paths share numbering, link and PDF logic. Keep transformations confined to the page-context features that need them and use the regression checks below when changing syntax support or runtime pins. |
| Publication | CI can publish from the wrong directory or pair a PDF with a different build if it reuses a path from an earlier run. | Use the site path and manifest printed by the same build, retain generation provenance in CI and verify the published artefact. The build receipt checks consistency within the selected generation. |
/// table-caption | <
    attrs: {id: tab-portable-rendering-risks}

Portable rendering risks and controls
///

See [Zensical coupling](zensical-coupling.md#coupling-portable-semantics) for the supported preparation boundaries and [PDF pipeline and API](pdf-internals.md) for the shared PDF implementation.

### Regression test requirements

When changing a parsing rule, add a regression case that exercises the boundary in the authored source. Use the ordinary build as the comparison for supported syntax.

- Check supported raw HTML with literal examples inside the block and active references after it. Include an inline HTML heading. Verify that ambiguous or unsupported HTML with affected syntax reports the original path and line.
- Check nested `///` and `////` blocks with numbered lists, tabs, admonitions, captions and fenced examples. Verify the rendered block structure, caption association and numbering, link targets and labels, and the preservation of literal text. Cover malformed fences and unsupported nesting or indentation with source-located diagnostics.
- Run both build modes for supported cases and compare their output. For changes to parsing rules or renderer versions, use the rendering catalogue and the standard Pages comparisons for Extensions, User Guide and Template. Run installed-wheel PDF parity checks when a change can affect the HTML consumed by the PDF pipeline.

The dedicated suite added for portable rendering collected **201 test cases from 83 test functions** through [PR #1137](https://github.com/buckwem/prodockit-extensions/pull/1137). The count includes parametrised cases. It excludes separate architecture checks, rendering catalogue tests and cross-project CI jobs. \ref{tab-portable-boundary-cases} lists 40 cases from that suite focused on the boundaries above.

| Focused coverage | Collected cases |
| --- | ---: |
| Raw HTML, including literal blocks, inline heading markup and affected-syntax diagnostics | 9 |
| Nested block rendering parity, including tabs, admonitions, lists, steps and captions | 7 |
| Diagnostics for unsupported container syntax, fencing, numbering or indentation | 24 |
/// table-caption | <
    attrs: {id: tab-portable-boundary-cases}

Focused tests for portable parsing boundaries
///

Collect the dedicated suite from a development checkout with `python -m pytest --collect-only -q tests/test_portable.py`.
