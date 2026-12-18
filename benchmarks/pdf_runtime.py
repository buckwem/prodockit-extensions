"""Measure sequential, matched PDF trials on the hosted Windows and Linux runners."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import platform
import time
from zipfile import ZipFile, is_zipfile

import psutil
from pypdf import PdfReader
import tarfile

BASE = Path(sys.argv[1]).resolve()
ROOT = BASE / "trials"
LEGACY = "0.82.0"
MANAGED = "0.100.0"
WINDOWS = os.name == "nt"
SYSTEM_PATH = (BASE / "inputs/clean-path.txt").read_text().strip()

def size(root):
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file() and not path.is_symlink())

def timed(where, log, argv, env):
    with log.open("w", encoding="utf-8") as output:
        start = time.perf_counter()
        with subprocess.Popen(list(map(str, argv)), cwd=where, env=env,
                              stdout=output, stderr=subprocess.STDOUT) as command:
            parent = psutil.Process(command.pid)
            peak = 0
            while command.poll() is None:
                try:
                    processes = [parent, *parent.children(recursive=True)]
                except psutil.NoSuchProcess:
                    processes = []
                for process in processes:
                    try:
                        peak = max(peak, process.memory_info().rss)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                if time.perf_counter() - start > 540:
                    command.kill()
                    raise TimeoutError(str(log))
                time.sleep(0.05)
            elapsed = time.perf_counter() - start
    if command.returncode:
        raise RuntimeError(f"{log.name} exited {command.returncode}:\n{log.read_text()[-4000:]}")
    if not peak:
        raise RuntimeError(f"No memory samples for {log}")
    return {"wall_seconds": round(elapsed, 3), "sampled_peak_rss_bytes": peak}


def environment(scripts, run, version):
    env = os.environ.copy()
    for variable in ("VIRTUAL_ENV", "PIP_CONSTRAINT", "PIP_NO_INDEX", "PIP_FIND_LINKS", "DYLD_LIBRARY_PATH",
                     "DYLD_FALLBACK_LIBRARY_PATH", "WEASYPRINT_DLL_DIRECTORIES"):
        env.pop(variable, None)
    path = [str(scripts)]
    if version == LEGACY:
        path.append(str(BASE / "legacy-node/bin"))
    path.append(SYSTEM_PATH)
    env.update(PATH=os.pathsep.join(path), PIP_CACHE_DIR=str(run / "pip-cache"), PIP_DISABLE_PIP_VERSION_CHECK="1",
               PIP_CONSTRAINT=str(BASE / "inputs/site-constraints.txt"), XDG_CACHE_HOME=str(run / "xdg-cache"), PYTHONUTF8="1")
    return env

def trial(version, number):
    run = ROOT / f"{version}-{number}"
    if (BASE / f"trial-{version}-{number}.json").is_file():
        return
    run.mkdir(parents=True)
    print(f"START {version} trial {number}", flush=True)
    project = run / "project"
    project.mkdir()
    venv = run / "venv"
    scripts = venv / ("Scripts" if WINDOWS else "bin")
    suffix = ".exe" if WINDOWS else ""
    wheel = BASE / ("inputs" if version == LEGACY else "candidate") / f"prodockit-{version}-py3-none-any.whl"
    with tarfile.open(BASE / "inputs/template.tar") as source:
        source.extractall(project, filter="data")
    shutil.copyfile(BASE / "inputs/harvard-cite-them-right.csl", project / "harvard-cite-them-right.csl")
    requirements = project / "requirements.txt"
    source = requirements.read_text()
    assert source.count("prodockit>=0.100.0") == 1
    requirements.write_text(source.replace("prodockit>=0.100.0", "prodockit"))
    path = project / "pdf-requirements.txt"
    source = path.read_text()
    assert source.count("weasyprint>=70.0") == 1
    path.write_text(source.replace("weasyprint>=70.0", "weasyprint==70.0"))
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    env = environment(scripts, run, version)
    node = shutil.which("node", path=env["PATH"])
    assert bool(node) == (version == LEGACY), node
    if node:
        assert subprocess.check_output([node, "--version"], env=env, text=True).strip() == "v22.23.5"
    result = {"version": version, "trial": number, "wheel_bytes": wheel.stat().st_size,
              "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}
    result["site_install"] = timed(project, run / "site-install.log", [
        scripts / ("python" + suffix), "-m", "pip", "install", "--no-index", "--find-links", BASE / "wheelhouse",
        "-c", BASE / "inputs/site-constraints.txt", "-r", requirements, wheel,
    ], env)
    result["venv_site_bytes"] = size(venv)
    cache = project / ".prodockit/cache/pdf"
    assert not cache.exists()
    result["site"] = timed(project, run / "site.log",
                            [scripts / ("zensical" + suffix), "build", "--clean", "--strict"], env)
    result["website_bytes"] = size(project / "public")
    after_site = cache / "current.json"
    site_runtimes = json.loads(after_site.read_text()) if after_site.exists() else {}
    assert set(site_runtimes) <= {"pandoc"}, site_runtimes
    result["site_prepared_runtimes"] = sorted(site_runtimes)
    result["site_runtime_cache_bytes"] = size(cache)
    result["cold_pdf"] = timed(project, run / "cold.log", [scripts / ("pdk" + suffix), "pdf"], env)
    result["venv_pdf_bytes"] = size(venv)
    (run / "freeze.txt").write_text(subprocess.check_output(
        [scripts / ("python" + suffix), "-m", "pip", "freeze"], text=True, env=env))
    result["managed_pdf_cache_bytes"] = size(cache)
    result["retained_archives_bytes"] = size(cache / "d")
    result["unpacked_runtime_bytes"] = size(cache / "r")
    result["all_project_cache_bytes"] = size(project / ".prodockit")
    current = json.loads((cache / "current.json").read_text())
    downloads = {p.name: p.stat().st_size for p in (cache / "d").iterdir() if p.is_file()}
    result["runtimes"] = {
        name: {"version": entry["version"], "archive_sha256": entry["sha256"], "download_url": entry["source_url"],
               "retained_archive_bytes": next((sz for filename, sz in downloads.items() if
                                              entry["sha256"][:16] in filename), None),
               "installed_bytes": size(cache / entry["path"])}
        for name, entry in current.items()
    }
    assert {"fonts", "mathjax", "mermaid", "pandoc"} <= set(result["runtimes"]), result["runtimes"]
    assert ("node" in current) == (version == MANAGED)
    assert ("weasyprint" in current) == (WINDOWS or version == MANAGED)
    installed = (run / "freeze.txt").read_text().lower()
    assert ("weasyprint==70.0" in installed) == (version == LEGACY and not WINDOWS), installed
    snapshots = {}
    results = []
    for count in range(3):
        pdf = project / "docs/site_documentation.pdf"
        reader = PdfReader(pdf)
        page_count = len(reader.pages)
        maths_entries = [i for i, page in enumerate(reader.pages, 1)
                         if "example of a TeX equation" in " ".join(page.extract_text().split())]
        assert int(page_count) >= 20 and len(maths_entries) == 1
        snapshots[f"output_{count}"] = {"pages": int(page_count), "maths_page": maths_entries[0],
                                         "bytes": pdf.stat().st_size}
        if count == 0:
            shutil.copyfile(pdf, BASE / f"pdf-{version}-{number}.pdf")
        if count < 2:
            results.append(timed(project, run / f"warm-{count + 1}.log", [scripts / ("pdk" + suffix), "pdf"], env))
    result["warm_pdf"] = results
    result.update(snapshots)
    result["warm_cache_unchanged"] = size(cache) == result["managed_pdf_cache_bytes"]
    result["runtime_download_payload_bytes"] = sum(
        item["retained_archive_bytes"] if name != "fonts" else 33_707_794 + 5_622_857
        for name, item in result["runtimes"].items()
    )
    wheels = {}
    for path in (run / "pip-cache").rglob("*.body"):
        if is_zipfile(path):
            with ZipFile(path) as archive:
                names = [name for name in archive.namelist() if name.endswith(".dist-info/WHEEL")]
            if names:
                wheels[names[0].split(".dist-info/")[0]] = path.stat().st_size
    assert bool(wheels) == (version == LEGACY and not WINDOWS), wheels
    result["pdf_wheel_payload_bytes"] = sum(wheels.values())
    result["pdf_wheel_payloads"] = wheels
    assert result["warm_cache_unchanged"]
    (BASE / f"trial-{version}-{number}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"PASS {version} trial {number}: cold {result['cold_pdf']['wall_seconds']} s", flush=True)


def main():
    for number in range(1, 4):
        for version in ((LEGACY, MANAGED) if number % 2 else (MANAGED, LEGACY)):
            trial(version, number)
    report = {
        "benchmark": "Complete maths PDF on a GitHub-hosted x64 runner",
        "host": {"platform": platform.platform(), "architecture": platform.machine(),
                 "runner_image": os.environ.get("ImageOS"),
                 "runner_image_version": os.environ.get("ImageVersion"),
                 "logical_cpus": psutil.cpu_count(), "memory_bytes": psutil.virtual_memory().total},
        "inputs": {"python": platform.python_version(), "zensical": "0.1.7", "markdown": "3.11.4",
                   "pymdown_extensions": "14.0", "weasyprint": "70.0", "node": "22.23.5",
                   "template_commit": "2fcb3bec5a16184fc793189cfbd36bc06817c423",
                   "managed_commit": "f7760c002dc5b776cb52f85b3202180dd67e297d"},
        "sample_interval_seconds": 0.05,
        "trials": {
            version: [json.loads((BASE / f"trial-{version}-{n}.json").read_text()) for n in range(1, 4)]
            for version in (LEGACY, MANAGED)
        },
    }
    (BASE / "benchmark.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
