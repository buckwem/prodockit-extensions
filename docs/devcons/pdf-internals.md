---
icon: lucide/file-cog
---

{{ pdk_heading_counter_reset(page) }}

# PDF pipeline and API

This \index{PDF pipeline} page is for contributors changing `prodockit.pdf` or calling its Python
API directly. Document authors should use [Generate a PDF](../pdf.md).

## Follow the pipeline

The PDF build starts only after Zensical has produced a complete website.
Prodockit reads those generated articles in navigation order, removes
website-only structure, and assembles one HTML document. Pandoc and the Lua
filter then prepare that document for WeasyPrint, which lays out the pages;
the optional final step extracts the index before the PDF is written.

\ref{fig-pdf-pipeline} shows this sequence across the top row and then the
bottom row. Each box names either the form of the document at that point or
the component responsible for the next change.

![Pipeline from the Zensical project through generated HTML, Pandoc and WeasyPrint to the final PDF](../assets/diagrams/33.1-pdf-pipeline.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-pdf-pipeline}

PDF generation pipeline
///

The public `prodockit pdf` command validates the completed Zensical site, reads
each navigation page's generated article, and constructs `Page` objects from
that output. It inspects those objects for active Mermaid and arithmatex
elements before discovering or constructing either optional renderer, then
pre-renders only the content that is present and calls the lower-level builder.
A generated index adds a second layout pass after term pages are known.

The command never invokes Zensical or cleans the configured `site_dir`.
Passing `--markdown-file` narrows only the pages assembled into the PDF; the
requested article must already exist in the completed site. This keeps a
single-page PDF quick without allowing it to conceal an incomplete website
build.

Run `zensical build --clean --strict` before `pdk pdf`. The completed site is
the single supported input; Prodockit no longer contains a second renderer
using undocumented Zensical Python interfaces.

## Compare the runtime architectures {: #pdf-runtime-architectures }

All three architectures use the completed Zensical site as input to the PDF
pipeline. They differ in how the PDF runtimes reach the project. Prodockit
0.100.0 uses managed runtimes on compatible systems. A fully bundled
distribution is being considered for a future release.

\ref{tab-pdf-runtime-architectures} compares installation, offline use and
release maintenance.

| Architecture | Runtime setup | Offline maths PDFs | Release maintenance |
|---|---|---|---|
| Released in 0.82.0 | System Node.js for PDF maths. The system-backed Unix renderer needs native PDF libraries. Installing these system prerequisites typically requires administrator access or sudo. | Install the host prerequisites and prepare the project cache while online. | Host updates supply Node.js and the native libraries. |
| Managed in 0.100.0 | With Python available on a compatible system, users install only the project's Python packages. Prodockit downloads, verifies and caches the PDF runtimes using a standard user account, without administrator access or `sudo`. | Prepare the required components while online, then reuse the project cache. | Prodockit maintains the runtime manifests, compatibility checks, licence inventories and SBOMs. |
| Fully bundled, being considered | A platform-specific distribution would include Python, Zensical, Prodockit and the PDF runtimes. | A first maths PDF could run offline once the distribution and project inputs were available locally. | Larger platform-specific distributions would need their own packaging, security updates and qualification. |
/// table-caption | <
    attrs: {id: tab-pdf-runtime-architectures}

PDF runtime architecture comparison
///

### Released architecture in 0.82.0

\ref{fig-pdf-runtime-082} shows where the project uses installed tools and
where Prodockit fetches components such as MathJax, Pandoc and fonts. On a
clean machine, installing the system prerequisites typically requires
administrator access or sudo. Windows x64 already has a standalone WeasyPrint
path.

![The 0.82.0 website and PDF workflow, with privileged installation of missing system prerequisites and a separate project cache for downloaded components.](../assets/architecture/pdf-runtimes/current-0.82.0.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-pdf-runtime-082}

Released PDF runtime architecture in 0.82.0
///

### Managed runtimes for 0.100.0

\ref{fig-pdf-runtime-managed} shows first-use downloads into
`.prodockit/cache/pdf/`. On compatible systems with Python already available,
users install only the project's Python packages. Prodockit handles Pandoc,
fonts and standalone WeasyPrint, plus Node.js and MathJax when the document
uses TeX maths. Downloading and running these tools requires only a standard
user account, without administrator access or `sudo`.

Hosts using the system-backed fallback still need the corresponding native
PDF libraries. See [Standalone renderer compatibility](../pdf.md#pdf-prerequisites)
for the supported platforms.

![The 0.100.0 website and PDF workflow, with verified first-use downloads supplying a project-local PDF runtime cache.](../assets/architecture/pdf-runtimes/managed-0.100.0.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-pdf-runtime-managed}

Managed PDF runtime architecture for 0.100.0
///

GitHub Releases remains the source for Prodockit's standalone WeasyPrint
bundles. Cloudflare remains an option for a future mirror. The
[runtime trust boundary](#pdf-runtime-trust-boundary) describes verification
before activation. The [ordinary and portable benchmark](#pdf-runtime-performance-portable)
measures the full site and maths PDF build with these managed runtimes.

### Fully bundled distribution under consideration

\ref{fig-pdf-runtime-fully-bundled} shows an alternative in which a
platform-specific distribution supplies the site builder and all standard PDF
runtimes at installation. With the project inputs already available locally,
the first maths PDF could run without a separate runtime download.

![A possible platform-specific distribution containing Python, Zensical, Prodockit and the PDF runtimes, producing website and PDF output.](../assets/architecture/pdf-runtimes/fully-bundled-being-considered.png){ .documentation-diagram }
/// figure-caption
    attrs: {id: fig-pdf-runtime-fully-bundled}

Fully bundled PDF runtime architecture under consideration
///

## Compare PDF build time and resource use {: #pdf-runtime-performance }

The same template and release revisions were measured within each operating
system. Each pair uses the same Zensical, Markdown, PyMdown Extensions, Node.js
and WeasyPrint versions. The tests use three fresh projects and six repeat
PDF builds per release. Reported wall times show the median and observed
range. Compare the two releases within each platform, since host hardware
and memory measurement vary.

### macOS ARM64 {: #pdf-runtime-performance-macos }

On 18 December 2026, the same template built a 30-page PDF in both releases on
an Apple M3 Mac with 24 GiB of RAM and macOS 26.6.2. The site used Python
3.14.8, Zensical 0.1.7, Markdown 3.11.4 and PyMdown Extensions 14.0. Both
PDFs used WeasyPrint 70.0 and Node.js 22.23.5. The released path used
externally provided Node.js and Homebrew PDF libraries. The managed candidate
used project-local Node.js and standalone WeasyPrint. Both rendered the
maths and Mermaid examples.

\ref{tab-pdf-runtime-performance} reports medians from three fresh project
runs and six repeat PDF builds per release. Wall times include the observed
ranges.

| Measurement {: width="44%" } | 0.82.0 released | 0.100.0 managed candidate |
|---|---:|---:|
| Strict site build | 9.7 s (9.4–9.8) | 8.3 s (7.9–8.3) |
| First full PDF after the site build | 23.0 s (20.3–23.7) | 38.0 s (34.6–42.3) |
| Strict site build and first PDF combined | 32.7 s (29.7–33.5) | 46.3 s (42.5–50.6) |
| Repeat full PDF from the same site and cache | 8.4 s (6.4–10.9) | 8.8 s (6.7–9.2) |
| First PDF peak resident memory | 211 MiB | 213 MiB |
| Repeat PDF peak resident memory | 213 MiB | 212 MiB |
| Prodockit wheel | 2.93 MiB | 2.94 MiB |
| Runtime download payload across site and first PDF | 91.2 MiB | 150.8 MiB |
| Additional PyPI wheels on first PDF use | 7.3 MiB | 0.0 MiB |
| Total download payload across site and first PDF | 98.5 MiB | 150.8 MiB |
| Python virtual environment after PDF build | 131 MiB | 95 MiB |
| Project PDF cache after PDF build | 268 MiB | 588 MiB |
| Python environment and project PDF cache combined | 399 MiB | 683 MiB |
/// table-caption | <
    attrs: {id: tab-pdf-runtime-performance}

PDF runtime benchmark on macOS ARM64
///

The median time for the first site and PDF together rose from 32.7 s to
46.3 s. Repeat PDFs took 8.4 s and 8.8 s respectively.
Download payloads totalled 98.5 MiB and 150.8 MiB across the
site and first PDF, counting release archive payloads and PDF-only Python wheels. Managing Node.js and
the standalone renderer added about 320 MiB to the project PDF cache
and reduced the virtual environment by about 36 MiB. The measured
environment and cache together grew by about 284 MiB.

Each trial started with a fresh project and virtual environment. The strict
site build prepared Pandoc for the bibliography, and the first PDF reused it.
Repeat PDFs reused the completed site and the project runtime cache. Timing
starts after the site’s Python dependencies and any host prerequisites are
installed. Memory is the maximum resident set size reported by
`/usr/bin/time -l`. Disk figures count logical bytes in the virtual
environment and project PDF cache. Host installations and pip’s download
cache sit outside those totals. [Raw macOS measurements and revisions](../assets/benchmarks/pdf-runtime-macos-arm64-0.100.0.json)

#### Portable rendering with managed PDF runtimes {: #pdf-runtime-performance-portable }

Both modes used the same managed runtimes and produced byte-identical
30-page maths PDFs from the migrated template. The median time for the first
site build and PDF was **37.7 s with ordinary rendering** and
**37.9 s with portable rendering**.
\ref{tab-pdf-runtime-performance-portable} includes the separate build stages,
repeat timings and resource use.

| Measurement | Ordinary + managed | Portable + managed |
|---|---:|---:|
| Prepare Pandoc for bibliography | Included in site build | 3.6 s (3.1–3.8) |
| Strict site build | 6.5 s (6.1–6.6) | 4.0 s (3.5–4.1) |
| First full PDF after the site build | 31.2 s (31.2–31.2) | 30.2 s (27.7–34.1) |
| First site and PDF combined, including Pandoc preparation | 37.7 s (37.4–37.8) | 37.9 s (34.4–41.8) |
| Repeat full PDF from the same site and cache | 7.9 s (6.8–9.3) | 8.1 s (7.2–8.6) |
| First PDF peak resident memory | 213 MiB | 314 MiB |
| Runtime download payload across site and first PDF | 116 MiB | 116 MiB |
| Project PDF cache after the first PDF | 588 MiB | 588 MiB |
/// table-caption | <
    attrs: {id: tab-pdf-runtime-performance-portable}

Ordinary and portable builds with managed runtimes on macOS ARM64
///

The same Apple M3 Mac ran three fresh projects per mode, alternating the
order, and two repeat PDFs per project. Every fresh project started with an
empty runtime cache and used the same pre-installed Python packages.
Portable runs prepared Pandoc with `pdk pdf --prepare pandoc` before
`pdk -p build --clean --strict --pandoc PATH`, then rendered with
`pdk -p pdf --manifest PATH`. The combined time sums these stages. Ordinary
runs used `pdk build --clean --strict` and `pdk pdf`. The ordinary site build
prepared Pandoc as part of bibliography rendering. Times exclude Python
installation. The build PATH contained no Node.js or Pandoc, and all runs
used the managed standalone WeasyPrint renderer. The site and PDF builds
ran without administrator elevation.

This run used template revision `c86f85f` and Prodockit revision
`1d33bed`. Use the two columns above to compare modes on these
revisions. [Raw measurements and runtime versions](../assets/benchmarks/pdf-runtime-template-portable-macos-0.100.0.json)

### Ubuntu 24.04 x64 {: #pdf-runtime-performance-ubuntu }

On Ubuntu, 0.82.0 used the host’s Pango libraries, Python WeasyPrint and
externally provided Node.js. The managed candidate selected the published
standalone Linux x64 renderer and project-local Node.js. Both paths produced
a 30-page PDF with maths on page 24.

\ref{tab-pdf-runtime-performance-ubuntu} gives results for the 4-vCPU
GitHub-hosted runner with Python 3.14.8.

| Measurement {: width="44%" } | 0.82.0 released | 0.100.0 managed candidate |
|---|---:|---:|
| Strict site build | 4.0 s (4.0–4.2) | 4.0 s (3.8–4.0) |
| First full PDF after the site build | 16.1 s (16.0–17.6) | 21.0 s (20.8–21.0) |
| Strict site build and first PDF combined | 20.1 s (20.0–21.7) | 25.0 s (24.6–25.0) |
| Repeat full PDF from the same site and cache | 8.1 s (8.0–8.1) | 9.5 s (9.4–9.7) |
| First PDF peak sampled resident memory | 241 MiB | 244 MiB |
| Repeat PDF peak sampled resident memory | 240 MiB | 244 MiB |
| Prodockit wheel | 2.93 MiB | 2.94 MiB |
| Runtime download payload across site and first PDF | 92.0 MiB | 156.9 MiB |
| Additional PyPI wheels on first PDF use | 11.2 MiB | 0.0 MiB |
| Total download payload across site and first PDF | 103.1 MiB | 156.9 MiB |
| Python virtual environment after PDF build | 161 MiB | 109 MiB |
| Project PDF cache after PDF build | 251 MiB | 594 MiB |
| Python environment and project PDF cache combined | 412 MiB | 703 MiB |
/// table-caption | <
    attrs: {id: tab-pdf-runtime-performance-ubuntu}

PDF runtime benchmark on Ubuntu 24.04 x64
///

[Raw Ubuntu 24.04 x64 measurements and revisions](../assets/benchmarks/pdf-runtime-ubuntu-x64-0.100.0.json)

### Windows Server 2025 x64 {: #pdf-runtime-performance-windows }

Both Windows paths used the same official standalone WeasyPrint archive.
The released path used externally provided Node.js, and the managed candidate
stores Node.js in the project cache. Both paths produced a 30-page PDF with
maths on page 24.

\ref{tab-pdf-runtime-performance-windows} gives results for the 4-vCPU
GitHub-hosted runner with Python 3.14.8.

| Measurement {: width="44%" } | 0.82.0 released | 0.100.0 managed candidate |
|---|---:|---:|
| Strict site build | 5.9 s (5.9–6.5) | 5.7 s (5.5–5.7) |
| First full PDF after the site build | 18.5 s (14.3–22.8) | 19.7 s (19.0–23.0) |
| Strict site build and first PDF combined | 24.5 s (20.3–29.4) | 25.4 s (24.7–28.6) |
| Repeat full PDF from the same site and cache | 8.4 s (8.2–8.7) | 10.7 s (10.6–11.9) |
| First PDF peak sampled resident memory | 294 MiB | 292 MiB |
| Repeat PDF peak sampled resident memory | 271 MiB | 298 MiB |
| Prodockit wheel | 2.93 MiB | 2.95 MiB |
| Runtime download payload across site and first PDF | 122.3 MiB | 156.2 MiB |
| Additional PyPI wheels on first PDF use | 0.0 MiB | 0.0 MiB |
| Total download payload across site and first PDF | 122.3 MiB | 156.2 MiB |
| Python virtual environment after PDF build | 106 MiB | 106 MiB |
| Project PDF cache after PDF build | 403 MiB | 532 MiB |
| Python environment and project PDF cache combined | 509 MiB | 637 MiB |
/// table-caption | <
    attrs: {id: tab-pdf-runtime-performance-windows}

PDF runtime benchmark on Windows Server 2025 x64
///

[Raw Windows Server 2025 x64 measurements and revisions](../assets/benchmarks/pdf-runtime-windows-x64-0.100.0.json)

These timings predate the [Windows stylesheet path fix](https://github.com/buckwem/prodockit-extensions/pull/1127).
They provide a baseline for [follow-up profiling](https://github.com/buckwem/prodockit-extensions/issues/1129).

The Windows and Linux trials followed the same site-then-PDF sequence as
macOS. Each first PDF started with the cache prepared during its own
strict site build. Each repeat reused that site's output and runtime cache.
The hosted measurements sample the largest resident process in the build
tree at 50 ms intervals. Windows reports the process working set. The macOS
table uses the operating system’s reported peak resident size.
[psutil memory definitions](https://psutil.io/api/#psutil.Process.memory_info)

## Use the public Python surface

Choose the public entry point that matches the caller's available input from
\ref{tab-devcons-pdf-internals-use-the-public-python-surface}.

| API {: width="42%" } | Purpose |
|---|---|
| `build_pdf_from_built_site()` | High-level build using navigation, settings, and the completed Zensical site |
| `build_pdf()` | Lower-level build from prepared `Page` objects |
| `Page` | One rendered source page plus its path, appendix, index, and running-header metadata |
| `PdfBuildError` | Build failure carrying the underlying command output |
| `build_source_bundle_from_zensical_config()` | High-level Markdown/configuration source-bundle build |
/// table-caption | <
    attrs: {id: tab-devcons-pdf-internals-use-the-public-python-surface}

Use the public Python surface
///

Of the entry points in
\ref{tab-devcons-pdf-internals-use-the-public-python-surface}, prefer
`build_pdf_from_built_site()` when a caller already has a Zensical
project. Use `build_pdf()` only when the caller owns page rendering and can
supply complete HTML and metadata.

```python
from prodockit.pdf.config import build_pdf_from_built_site

output = build_pdf_from_built_site("zensical.toml")
print(output)
```

The CLI wraps these functions with progress reporting, captured diagnostics,
and non-zero exit status; the functions return paths or raise exceptions.

## Know the internal modules

\ref{tab-devcons-pdf-internals-know-the-internal-modules} maps each internal
module to the transformation it owns.

| Module {: width="36%" } | Responsibility |
|---|---|
| `prodockit.project_config` | Direct TOML/YAML reading for the settings Prodockit consumes |
| `prodockit.pdf.site` | Completed-site validation and generated-page extraction |
| `prodockit.pdf.config` | Navigation, metadata, optional renderers, and high-level entry points |
| `prodockit.pdf.build` | Pipeline orchestration and external-command execution |
| `prodockit.pdf.html` | Page fix-ups, front matter, web/PDF-only content, and heading structure |
| `prodockit.pdf.lua` | Pandoc Lua filter generation |
| `prodockit.pdf.css` | Renderer foundations, dynamic page settings, running headers/footers, and duplex layout |
| `docs/stylesheets/pdk-pdf.css` | Managed PDF presentation defaults that authors can override in `print.css` |
| `prodockit.pdf.icons` | Project icon discovery and SVG recovery from built CSS |
| `prodockit.pdf.mermaid` | Isolated Python Mermaid rendering and diagram assets |
| `prodockit.pdf.source_bundle` | Markdown/configuration source PDF |
| `prodockit.pdf.index` | Marker extraction, term-page mapping, and generated index |
| `prodockit.pdf.release` | Host release lookup for cover markers |
| `prodockit.pdf.runtime_config` | Strict project-root `pdk-pdf.toml` policy and supported defaults |
| `prodockit.pdf.runtime_store` | Project-local locks, archive validation, smoke tests, atomic activation, and fallback state |
| `prodockit.pdf.runtime_prepare` | Provider-gated `pdk pdf --prepare` orchestration |
| `prodockit.pdf.weasyprint_runtime` | Official Windows x64 artifact pin, bounded download, absolute-path probe, and cache executable resolution |
/// table-caption | <
    attrs: {id: tab-devcons-pdf-internals-know-the-internal-modules}

Know the internal modules
///

Use \ref{tab-devcons-pdf-internals-know-the-internal-modules} to locate the
owner of a transformation before changing it. Keep transformation stages
narrow. A change to HTML normalisation, CSS, the
Lua filter, or an external tool can affect every page, so verify the complete
PDF and built-output tests rather than relying on a unit test of the changed
module alone.

### Preserve source-bundle boundaries

The `prodockit source-bundle` command includes root `README.md`, Markdown below
`docs_dir`, and the active Zensical config. Root-level generated Markdown such
as changelog, contribution, and licence files stays outside that boundary. It
is intentionally separate from the rendered-document
pipeline: it discovers files with git, writes a self-contained HTML document,
and calls WeasyPrint without Pandoc. The lower-level source-bundle API can
discover every non-ignored text file for a specialised caller, but that is not
the command-line default.

### Preserve real footer markup

Copyright text can contain links and line breaks, so it cannot be flattened
into a CSS string. The PDF pipeline writes it as an HTML element and places it
in the repeated footer with CSS Paged Media's `position: running()` and
`content: element()`. Check the finished PDF when changing this path;
intermediate HTML alone does not prove that links or line breaks survived.

## Preserve the runtime trust boundary {: #pdf-runtime-trust-boundary }

`pdk-pdf.toml` contains committed intent only. Machine-specific resolved
state belongs below `.prodockit/cache/pdf/`, rooted beside the selected
Zensical configuration so separate projects and virtual environments never
share an active runtime accidentally.

Providers may resolve an approved artifact and copy it into a requested
staging path. They do not choose its activation path or extract it themselves.
The common store verifies the exact SHA-256, rejects traversal, links,
duplicate paths, encrypted ZIP members, special TAR members, excessive entry
counts and excessive expansion, checks required content, then runs the
provider's fresh-runtime probe. Only that validated staging directory can be
atomically activated. A failure retains and reports the current or previous
known-good runtime.

The first G1 dependency baseline was measured on the development macOS ARM64
environment on 19 September 2026. These are installed-file sizes rather than
download sizes and are evidence for later optionalisation, not release
budgets. \ref{tab-pdf-runtime-baseline} records that starting point.

| Base distribution | Resolved version | Installed files | Installed bytes |
|---|---:|---:|---:|
| `pypdf` | 6.18.0 | 124 | 3,990,895 |
| `mermaidx` | 0.9.5 | 48 | 5,364,347 |
| `quickjs-ng` | 0.16.2.1 | 9 | 1,249,527 |
/// table-caption | <
    attrs: {id: tab-pdf-runtime-baseline}

G1 base dependency baseline
///

Importing `prodockit.cli` did not import any of those three distributions;
the measured wall time was 0.36 seconds on that host. Repeat the installed
size and cold-import measurement in G5 before removing the PDF-only packages
from the base dependency set.

The G2 lazy boundary uses the same HTML parser as the lower-level missing-
renderer warnings. On the 60-page contributor guide built on macOS ARM64, a
20-run sample detected the required renderers in a median 84.39 ms (maximum
89.79 ms). The parser is platform-independent Python and is covered on the
supported macOS, Ubuntu, and Windows test matrix. Plain-page configuration
tests replace Mermaid and MathJax discovery and construction with hard
failures, proving that unused components perform no probe, worker, directory,
install, or network work; active Mermaid and maths fixtures prove the existing
callbacks and output inputs remain selected when required. G2 changed no
default renderer and made the external Mermaid fallback independently deletable;
that fallback and its configuration were subsequently removed.

## Preserve actionable errors

`PdfBuildError` reports which external command failed and retains its captured
output. `BuiltSiteError` identifies a failed Zensical command, a missing
generated article, or a generated HTML layout that no longer exposes the
expected article. The legacy wrapper separately names a changed private
Zensical render-result shape. Do not replace these with an unlabelled
subprocess status or raw selector failure; callers need to know which boundary
changed.

Pandoc invokes WeasyPrint without its quiet (`-q`) flag so renderer errors are
not suppressed behind a generic PDF failure. Output is still captured rather
than streamed: successful builds do not print renderer warnings, and failures
retain the captured text in `PdfBuildError.stderr`. Callers displaying that
text must redact credentials and private document URLs and apply sensible
output limits; captured diagnostics are not automatically safe to publish.

`MermaidRenderError` identifies the failed diagram number and a bounded failure
category without echoing diagram source. It stops the supported PDF pipeline
before Pandoc can replace the requested PDF or the result can be copied into
the built site. `MermaidBackendUnavailableError` remains separate because a
missing or corrupt prepared runtime needs different corrective action.
