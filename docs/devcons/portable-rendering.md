---
icon: lucide/workflow
---

{{ pdk_heading_counter_reset(page) }}

# Portable rendering {: #portable-rendering }

Portable rendering is an opt-in way to build and preview a Prodockit project. The **Prodockit Markdown preprocessor** resolves cross-references and establishes heading and caption numbering for both the website and the PDF. Zensical renders the prepared Markdown into website HTML, which the existing PDF renderer then uses. Both workflows start from the same Markdown, configuration and styles.

## Why prepare the source first

Cross-page links, chapter and caption numbering, and other features that collect targets need to know which source page owns each heading or definition. In the ordinary path, the Markdown extension receives a renderer instance. Prodockit's adapter calls the undocumented `ContextPreprocessor.from_markdown(markdown).page.path` API to get the current source page path. The extensions use that path to select the page's chapter or appendix numbering and to resolve references as same-page anchors or relative links to other pages. A change to that API can affect links or numbering even when a build completes. See [Zensical coupling](zensical-coupling.md#coupling-remaining-api).

The Prodockit Markdown preprocessor reads page paths from the project and passes them explicitly to shared collection and numbering rules. It resolves affected features before calling Zensical through its public CLI. This limits the migration to features that need the private context and gives the project a way to qualify newer Markdown toolchains, including the planned Rust-based path. The prototype still uses the supported Zensical and Markdown toolchain. Compatibility with a future renderer requires separate qualification. The migration is tracked in [issue #1072](https://github.com/buckwem/prodockit-extensions/issues/1072).

## What changes for an author

The black concentric mark identifies a Prodockit component. Zensical's orange logo identifies its renderer. [Prodockit website logo](../assets/logo_black.png), [Zensical logo](https://github.com/zensical/docs/blob/master/docs/assets/zensical.svg).

### Ordinary workflow

![The pdk build or serve command calls Zensical, whose Markdown renderer invokes the Prodockit Markdown extensions. The extensions use an undocumented Zensical API to obtain the current source page path for cross-references and numbering. The PDF pipeline reads the website HTML.](../assets/diagrams/portable-ordinary-rendering.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-ordinary-rendering}

The ordinary build, preview and PDF workflow
///

Run `pdk build --clean --strict` before `pdk pdf`, or use `pdk serve` for a live website preview. `pdk build` and `pdk serve` call Zensical, whose Markdown renderer invokes the configured Prodockit extensions as it renders each page. The PDF command reads the completed site from the configured site directory.

### Opt-in portable workflow

![The Prodockit build outline encloses the Markdown preprocessor and Zensical. The preprocessor resolves cross-references and numbering, then Prodockit calls Zensical through its public CLI as an external renderer. Solid and dashed arrows show the website HTML and the captured inputs that reach the PDF pipeline.](../assets/diagrams/portable-opt-in-rendering.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-opt-in-rendering}

The portable website and PDF workflow
///

In ordinary mode, the dotted outline sits inside Zensical, which invokes the Prodockit Markdown extensions as it renders each page. In portable mode, the dotted outline groups the build steps Prodockit orchestrates. **1 Prodockit Markdown preprocessor** resolves cross-references and numbering and writes the prepared generation. Prodockit then calls **2 Zensical** through its public CLI as an external renderer. Zensical builds the website from the prepared Markdown.

**3 PDF pipeline** takes two inputs. The solid arrow carries the completed website HTML from Zensical. The dashed arrow shows the separate file hand-off from step 1. The PDF command reads the manifest to select the generation, verifies the post-build receipt, and uses the captured project configuration, page front matter and assets. The resolved cross-reference links and labels arrive in the website HTML.

Install the optional dependencies with `pip install 'prodockit[portable]'` alongside the project's normal renderers. Pass `--portable` or `-p` before each command that should use portable mode.

```bash
pdk -p build --clean --strict
pdk -p pdf --manifest /path/from/build/manifest.json
```

Use the manifest path printed by the build. The website and PDF are written under the selected generation inside `.pdk/portable/`. In a Pages workflow, use the reported website directory as the site artefact. If the deployment offers the generated PDF as a website download, copy it from the generation's `pdf/` directory into the deployment artefact.

For a project that uses the Pandoc bibliography extension, pass `--pandoc /path/to/pandoc` to the portable build or preview command.

Run `pdk -p serve` for preview. The supervisor watches the original files and prepares a new generation when inputs change. Switch back by running the ordinary commands without the flag. You can switch with the same source files because portable preparation writes its own copies.

## Portable rendering in detail {: #how-the-prodockit-markdown-preprocessor-works }

The detailed diagram keeps the overview's three stages in the same left-to-right positions. It adds **1a–1c** for source preparation, **2a–2b** for website rendering and validation, and **3a–3b** for PDF generation. The preview branch uses the verified website and loops back to step 1 when the authored inputs change.

![Prodockit captures the project, resolves cross-page semantics, and writes a prepared generation. Zensical builds the candidate. Validation records a receipt before the website is used for preview or PDF rendering. On a failed preview update the previous generation remains available.](../assets/diagrams/portable-rendering-architecture.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-rendering-architecture}

The portable workflow with the same stage positions and arrows as the overview
///

1. `portable.project` and `portable.inputs` read the original configuration, navigation, Markdown, assets and supported dependencies. The captured inputs include supported cover values such as the template release, repository URL and word count. The workspace lock prevents overlapping portable operations in one project.
2. `portable.compiler` collects page identities, targets and numbering in source order. `prodockit.semantics` supplies shared rules for headings, captions and cross-reference labels. The preprocessor resolves affected links and writes only the source transformations it owns. Native layout, styles, content tabs and other qualified features still render through Zensical.
3. Prodockit writes a generation containing prepared Markdown and configuration, snapshots of dependencies, and a manifest. Source maps connect transformed spans to their original files. Input and generated-file fingerprints let Prodockit detect changes and reject incomplete preparations.
4. Prodockit calls Zensical's public CLI to build the candidate website. Prodockit checks the prepared inputs and rendered HTML, including expected headings, anchors and links, and writes a site receipt. The preview supervisor checks that the replacement server responds before making the candidate current. If a candidate fails, the previous preview is retained or restarted.
5. The portable PDF command selects the completed build by manifest, verifies the site receipt and freshness, then passes its HTML and captured assets to the existing PDF pipeline. Prodockit rechecks the inputs before writing the PDF under that generation.

### What changes in the prepared Markdown

The example shows **1b Compile source** within **1 Prodockit Markdown preprocessor**. Here, `setup.md` is the second numbered chapter in the navigation. The preprocessor records the heading's page, ID and chapter number, then writes an explicit `#install` ID and turns `\ref{install}` into a link labelled `2 Install`. In step 2, Zensical renders the prepared Markdown and turns `setup.md#install` into the website URL `setup/#install`. The PDF pipeline reads that same resolved link from the website HTML.

![Before preparation, index.md refers to Install with a ref command and setup.md contains a plain Install heading. After preparation, both headings have explicit IDs and the reference is an HTML link to setup.md#install labelled 2 Install.](../assets/diagrams/portable-markdown-transformation.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-portable-markdown-transformation}

A cross-page reference in authored Markdown and the prepared generation
///

## Website build parity and resource use

Standard CI builds the Extensions, User Guide and Template sites with the candidate wheel in both modes. It uses the canonical GitHub Pages configurations with a test analytics ID and checks the canonical homepage URL and consent controls. It compares every generated file by path and bytes, including the HTML, navigation, search index and assets. The portable build receipt is the sole exception. The comparison ends at website rendering, before deployment-only steps. The installed-wheel PDF workflow checks PDF parity separately. Both modes use the same declarative branding settings while the pinned User Guide and Template revisions still carry their original Python branding helper.

### Before and after on macOS

The measurements compare ordinary and portable website builds from the same source snapshots with the same candidate wheel. Each value for time and memory is the median of three clean builds per mode, run sequentially with alternating order. The baseline used `pdk build --clean --strict`. The portable runs used `pdk -p build --clean --strict --pandoc PATH`, with the same prepared Pandoc used by the ordinary builds. Both commands pointed to the same canonical Pages configuration for each project.

The run used an eight-core Apple M3 with 24 GB of RAM, macOS 26.6.2, Python 3.14.8, Zensical 0.1.3 and Pandoc 3.10.1. Source revisions were `3a964b0` for Extensions, `b4e8bf6` for User Guide and `e5f09f8` for Template. The wheel included the image-hotspot block-boundary fix. Runtime preparation, dependency installation and PDF generation were outside the measured command.

| Site | Elapsed time (s) | CPU time (s) | Peak resident memory (MiB) | Retained build files (MiB) | Website payload (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Extensions | 14.28 → 24.11 | 7.30 → 14.61 | 122.4 → 299.0 | 30.0 → 56.6 | 20.1 in both |
| User Guide | 4.44 → 7.53 | 1.83 → 3.20 | 96.5 → 256.8 | 10.7 → 25.5 | 8.9 in both |
| Template | 5.47 → 10.90 | 2.03 → 2.60 | 119.9 → 247.0 | 7.8 → 17.5 | 5.9 in both |

The arrows read ordinary → portable. macOS `/usr/bin/time -l` reported elapsed time, user and system CPU time, and maximum resident set size. Disk figures sum logical file sizes. Ordinarily that is the website and its renderer cache. For portable mode it is one complete generation, including the website, prepared Markdown, captured inputs, renderer cache and manifest. Both figures exclude shared runtime caches. Retaining multiple portable generations increases disk use.

Portable builds took about 1.7 to 2.0 times as long in these measurements. The preprocessor captures inputs, resolves the source and validates the completed website, adding work and retained files while the website payload stays identical. These measurements cover clean website builds on one machine. Preview refresh and PDF times require separate measurements.

## Additional risks and controls

| Area | Risk added by the preprocessor | Control and remaining exposure |
| --- | --- | --- |
| Stability | The preprocessor and Zensical can interpret the same Markdown differently, particularly inside nested blocks, macros and plugin-generated content. Changes can affect link labels, numbering, search text and PDF pagination. | Prodockit refuses unsupported constructs and validates anchors and resolved links in the built site. Compare HTML, search and PDF output on the extensions, User Guide and Template projects. Coverage remains bounded by the specimens and real projects tested. |
| Resilience | An interrupted build can leave a workspace lock or old generations. A rapid edit or a change to a dependency can invalidate a prepared site or PDF request. | Candidate directories and fingerprints keep incomplete or stale output from becoming current. Preview can retain or restart the last working server. A failed restart can still interrupt preview, and abandoned generations use disk space. |
| Maintainability | Contributors now support two build paths, source maps, generation metadata and a list of qualified Markdown features. A dependency update can require changes in either adapter. | Both paths share numbering, link and PDF logic. Keep transformations confined to the page-context features that need them. Use the standard regression suite, rendering catalogue, installed-wheel checks and cross-project comparisons before broadening support or changing runtime pins. |
| Publication | CI can publish from the wrong directory or pair a PDF with a different build if it reuses a path from an earlier run. | Use the site path and manifest printed by the same build, retain generation provenance in CI and verify the published artefact. The build receipt checks consistency within the selected generation. |

See [Zensical coupling](zensical-coupling.md#coupling-portable-semantics) for the supported preparation boundaries and [PDF pipeline and API](pdf-internals.md) for the shared PDF implementation.
