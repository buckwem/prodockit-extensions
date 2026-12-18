"""Stage verified public inputs outside the benchmark timing."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
from urllib.request import urlretrieve
from zipfile import ZipFile

base = Path(sys.argv[1]).resolve()
candidate = Path(sys.argv[2]).resolve()
inputs = base / "inputs"
wheels = base / "wheelhouse"
paths = (inputs, wheels, base / "candidate", base / "legacy-node/bin", base / "system-tools")
for path in paths:
    path.mkdir(parents=True)
constraints = Path(__file__).with_name("site-constraints.txt")
shutil.copyfile(constraints, inputs / constraints.name)

def download(url, path, digest=None):
    for attempt in range(3):
        try:
            urlretrieve(url, path)
            if digest and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Checksum mismatch for {url}")
            return
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2**attempt)

template = "2fcb3bec5a16184fc793189cfbd36bc06817c423"
download(f"https://codeload.github.com/buckwem/prodockit-template/tar.gz/{template}",
         inputs / "upstream-template.tar.gz")
source = base / "template-source"
source.mkdir()
with tarfile.open(inputs / "upstream-template.tar.gz") as archive:
    archive.extractall(source, filter="data")
with tarfile.open(inputs / "template.tar", "w") as archive:
    for path in sorted((source / f"prodockit-template-{template}").iterdir()):
        archive.add(path, arcname=path.name)
download("https://www.zotero.org/styles/harvard-cite-them-right",
         inputs / "harvard-cite-them-right.csl",
         "9cc8926ae7b15b97ef3ac149e5dcd5e0651d3cd201c423e7d171e2e42ae28b20")
if os.name == "nt":
    suffix = "win-x64.zip"
    node_sha = "4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3"
else:
    suffix = "linux-x64.tar.xz"
    node_sha = "cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8"
node_name = f"node-v22.23.5-{suffix}"
download(f"https://nodejs.org/dist/v22.23.5/{node_name}", inputs / node_name, node_sha)
binary_dir = base / "legacy-node/bin"
if os.name == "nt":
    binary = binary_dir / "node.exe"
    with ZipFile(inputs / node_name) as archive:
        binary.write_bytes(archive.read("node-v22.23.5-win-x64/node.exe"))
    system = Path(os.environ["SystemRoot"])
    clean_path = os.pathsep.join(map(str, (system / "System32", system)))
else:
    binary = binary_dir / "node"
    with tarfile.open(inputs / node_name) as archive:
        executable = archive.extractfile("node-v22.23.5-linux-x64/bin/node")
        assert executable is not None
        with executable, binary.open("wb") as output:
            shutil.copyfileobj(executable, output)
    binary.chmod(0o755)
    tools = base / "system-tools"
    for name in ("bash", "sh", "env", "git", "uname", "which", "dirname"):
        if target := shutil.which(name):
            (tools / name).symlink_to(target)
    clean_path = str(tools)
assert subprocess.check_output([binary, "--version"], text=True).strip() == "v22.23.5"
(inputs / "clean-path.txt").write_text(clean_path)
pip = [sys.executable, "-m", "pip"]
subprocess.run([*pip, "download", "--only-binary=:all:", "--no-deps", "--dest", str(inputs),
                "prodockit==0.82.0"], check=True)
subprocess.run([*pip, "wheel", "--no-deps", "--wheel-dir", str(base / "candidate"), str(candidate)],
               check=True)
for wheel in (inputs / "prodockit-0.82.0-py3-none-any.whl",
              base / "candidate/prodockit-0.100.0-py3-none-any.whl"):
    subprocess.run([*pip, "download", "--only-binary=:all:", "--dest", str(wheels), "-c",
                    str(constraints), str(wheel), "zensical", "markdown", "pymdown-extensions",
                    "mkdocstrings-python"], check=True)
