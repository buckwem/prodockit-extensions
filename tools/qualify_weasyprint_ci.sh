#!/bin/sh
# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT
set -eu

work=$1
base_python=$2
source_root=$3
export PDK_WEASYPRINT_CANDIDATE=$4

cd "$work"
mkdir -p bin evidence
"$base_python" -m venv venv
export PATH="$work/bin:$work/venv/bin:/usr/bin:/bin"
unset DYLD_LIBRARY_PATH DYLD_FALLBACK_LIBRARY_PATH LD_LIBRARY_PATH
if [ "$(uname -s)" = Linux ]; then
  # setup-python's interpreter needs its own libpython in this container.
  export LD_LIBRARY_PATH="$(dirname "$(dirname "$base_python")")/lib"
fi
python -m pip wheel --no-deps --wheel-dir wheel "$source_root"
python -m pip install wheel/*.whl pypdf
python "$source_root/tools/qualify_weasyprint_candidate.py" --install-candidate-manifest
printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' \
  "$work/venv/bin/python" "$source_root/tools/qualify_weasyprint_candidate.py" > bin/pdk
chmod +x bin/pdk

uname -m > evidence/platform.txt
id >> evidence/platform.txt
if [ "$(uname -s)" = Linux ]; then
  getconf GNU_LIBC_VERSION >> evidence/platform.txt
  if command -v sudo; then
    echo "The clean Linux environment already exposes sudo" >&2
    exit 1
  fi
else
  sw_vers >> evidence/platform.txt
fi

python "$source_root/tools/qualify_standalone_weasyprint.py" --multi-page project
cp project/docs/site_documentation.pdf project/qualification.cdx.json \
  project/qualification-licences.tsv project/formulae/*.svg evidence/
