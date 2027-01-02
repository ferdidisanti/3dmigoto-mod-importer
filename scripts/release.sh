#!/usr/bin/env bash
# Publishes the version in migoto_mod_importer/blender_manifest.toml as a GitHub release.
# With --dry-run it only builds the files and the notes in dist/.
set -euo pipefail
cd "$(dirname "$0")/.."

version=$(sed -n 's/^version = "\(.*\)"/\1/p' migoto_mod_importer/blender_manifest.toml)
if ! [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "The version in migoto_mod_importer/blender_manifest.toml is not like 1.2.3: $version"
  exit 1
fi
if [ "$version" = 0.0.0 ]; then
  echo "Version 0.0.0 is never published."
  exit 0
fi
tag="v$version"

if [ "${1:-}" != --dry-run ]; then
  found=$(git ls-remote origin "refs/tags/$tag")
  if [ -n "$found" ]; then
    echo "$tag exists, so there is nothing to publish."
    exit 0
  fi
fi

mkdir -p dist
# The notes are the part of CHANGELOG.md below the heading of this version.
awk -v version="$version" '
  /^## / { on = ($2 == version); next }
  on
' CHANGELOG.md > dist/notes.md
if ! grep -q "[^[:space:]]" dist/notes.md; then
  echo "CHANGELOG.md has no notes below \"## $version\"."
  exit 1
fi

python -m unittest discover tests

folder=docs
files=("3dmigoto_mod_importer-v$version.zip")
# tools/package.py makes the zip in the release pull request, and Blender installs that same file.
python - "$folder/${files[0]}" <<'P'
import hashlib
import json
import sys
import zipfile
from pathlib import Path

zip_file = Path(sys.argv[1])
entry = json.loads(Path("docs/index.json").read_text("utf-8"))["data"][0]
if entry["archive_hash"] != "sha256:" + hashlib.sha256(zip_file.read_bytes()).hexdigest():
    sys.exit("docs/index.json does not match the zip. Run python tools/package.py.")
sources = [p for p in Path("migoto_mod_importer").iterdir() if p.is_file()]
expected = {p.name: p.read_bytes() for p in [*sources, Path("README.md"), Path("LICENSE")]}
with zipfile.ZipFile(zip_file) as z:
    if {name: z.read(name) for name in z.namelist()} != expected:
        sys.exit("The zip does not have the current files. Run python tools/package.py.")
P

printf '\n## SHA-256\n\n```\n%s\n```\n' "$(cd "$folder" && sha256sum -t "${files[@]}" | sed 's/ \*/  /')" >> dist/notes.md

if [ "${1:-}" = --dry-run ]; then
  cat dist/notes.md
  exit 0
fi

gh release create "$tag" "${files[@]/#/$folder/}" \
  --target "$(git rev-parse HEAD)" \
  --title "$tag - 3DMigoto Mod Importer" \
  --notes-file dist/notes.md \
  --latest
