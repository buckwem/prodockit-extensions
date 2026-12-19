# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Compare both rendering paths for the canonical GitHub Pages build inputs."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from prodockit.pdf.pandoc_runtime import executable_in_runtime
from prodockit.pdf.runtime_prepare import current_runtime_environment, prepare_pandoc_runtime

# The pinned companion revisions still carry a Python branding helper. Apply
# equivalent declarative settings to both builds in a temporary configuration.
BRANDING = """
[project.extra.pdk_branding.default.variables]
is_surrey = false

[project.extra.pdk_branding.default.assets]
"assets/logo_black.png" = "assets/logo_default_black.png"
"assets/logo_white.png" = "assets/logo_default_white.png"

[project.extra.pdk_branding.hosts."surrey.ac.uk".variables]
is_surrey = true

[project.extra.pdk_branding.hosts."surrey.ac.uk".assets]
"assets/logo_black.png" = "assets/logo_surrey_black.png"
"assets/logo_white.png" = "assets/logo_surrey_white.png"
"""
CANONICAL_URLS = {
    "prodockit-extensions": "https://prodockit.org/",
    "prodockit-userguide": "https://docs.prodockit.org/",
    "prodockit-template": "https://template.prodockit.org/",
}
MEASUREMENT_ID = "G-TEST123"
BUILD_RECEIPT = Path(".pdk-build.json")


def run(command: list[str], root: Path) -> str:
    result = subprocess.run(
        command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, check=False,
    )
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    return result.stdout


def configure(project: str, root: Path) -> Path:
    source = root / "zensical.toml"
    destination = root / ".zensical-pages-parity.toml"
    arguments = [sys.executable, "tools/canonical_site_config.py",
                 str(source), str(destination), MEASUREMENT_ID]
    if project == "prodockit-template":
        arguments.append(CANONICAL_URLS[project])
    run(arguments, root)
    settings = tomllib.loads(destination.read_text(encoding="utf-8"))["project"]
    if project != "prodockit-extensions" and "pdk_branding" not in settings.get("extra", {}):
        data = destination.read_text(encoding="utf-8")
        # Keep the original project helper available to its own tools and tests.
        data, count = re.subn(
            r'^module_name = "macros"$', 'module_name = "_pages_parity_macros"',
            data, flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError("expected one project macro module in the pinned configuration")
        (root / "_pages_parity_macros.py").write_text(
            "from prodockit.zensical_macros import define_env as define_env\n",
            encoding="utf-8",
        )
        destination.write_text(data.rstrip() + "\n" + BRANDING, encoding="utf-8")
    return destination


def build(root: Path, config: Path, *, pandoc: Path | None = None) -> Path:
    options = ["build", "--config-file", str(config), "--clean", "--strict"]
    pdk = str(Path(sys.executable).with_name("pdk"))
    if pandoc is None:
        run([pdk, "--ordinary", *options], root)
        settings = tomllib.loads(config.read_text(encoding="utf-8"))["project"]
        return root / settings.get("site_dir", "site")

    result = run([pdk, "-p", *options, "--pandoc", str(pandoc)], root)
    marker = "Portable site: "
    paths = [Path(line.removeprefix(marker)) for line in result.splitlines()
             if line.startswith(marker)]
    if len(paths) != 1 or not (paths[0] / BUILD_RECEIPT).is_file():
        raise ValueError("portable build did not report one completed site with its receipt")
    return paths[0]


def inventory(site: Path) -> dict[Path, str]:
    files = {}
    for path in site.rglob("*"):
        if path.is_file():
            with path.open("rb") as stream:
                files[path.relative_to(site)] = hashlib.file_digest(stream, "sha256").hexdigest()
    return files


def compare(project: str, ordinary: Path, portable: Path) -> str:
    if ordinary.resolve() == portable.resolve():
        raise ValueError("the builds used the same output directory")
    for site in (ordinary, portable):
        homepage = (site / "index.html").read_text(encoding="utf-8")
        if MEASUREMENT_ID not in homepage or 'href="#__consent"' not in homepage:
            raise ValueError(f"{site} did not render the canonical analytics and consent controls")
        if f'<link rel="canonical" href="{CANONICAL_URLS[project]}">' not in homepage:
            raise ValueError(f"{site} did not render its canonical homepage URL")
        if not (site / "search.json").is_file():
            raise ValueError(f"{site} did not build its search index")
        if project == "prodockit-template" and not (site / "objects.inv").is_file():
            raise ValueError(f"{site} did not build the Template's inventory")

    before, after = inventory(ordinary), inventory(portable)
    # The receipt is build provenance for portable PDF and validation.
    del after[BUILD_RECEIPT]
    differences = {
        "Missing from portable": before.keys() - after.keys(),
        "Added by portable": after.keys() - before.keys(),
        "Different bytes": {path for path in before.keys() & after.keys()
                            if before[path] != after[path]},
    }
    if any(differences.values()):
        detail = "\n".join(
            f"{label} ({len(paths)}): {', '.join(path.as_posix() for path in sorted(paths))}"
            for label, paths in differences.items() if paths
        )
        raise ValueError(f"{project} Pages output differs\n{detail}")
    html_count = sum(path.suffix == ".html" for path in before)
    return f"{project} matched byte-for-byte across {len(before)} files ({html_count} HTML pages)."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", choices=CANONICAL_URLS)
    parser.add_argument("checkout", type=Path)
    args = parser.parse_args()
    root = args.checkout.resolve()
    try:
        config = configure(args.project, root)
        runtime = current_runtime_environment()
        prepared_pandoc = prepare_pandoc_runtime(config, environment=runtime)
        pandoc = executable_in_runtime(prepared_pandoc.path, runtime)
        ordinary = build(root, config)
        portable = build(root, config, pandoc=pandoc)
        summary = compare(args.project, ordinary, portable)
        settings = tomllib.loads(config.read_text(encoding="utf-8"))["project"]
        if settings.get("extra", {}).get("pdk_build_mode") == "portable":
            pdk = str(Path(sys.executable).with_name("pdk"))
            expected = inventory(ordinary)
            run([pdk, "build", "-f", str(config), "--clean", "--strict"], root)
            actual = inventory(ordinary)
            del actual[BUILD_RECEIPT]
            if actual != expected:
                raise ValueError("default build differs from the validated Pages output")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(summary)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(step_summary).open("a", encoding="utf-8") as stream:
            print(summary, file=stream)


if __name__ == "__main__":
    main()
