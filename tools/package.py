# SPDX-License-Identifier: GPL-3.0-or-later
"""python tools/package.py     (Python 3.11 or newer)

Builds the extension and the online repository that Blender updates it from, both in docs/,
which GitHub Pages serves. The zip in docs/ is also the one to attach to the GitHub release.
"""
import hashlib
import json
import re
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SOURCE = ROOT / "migoto_mod_importer"

manifest = tomllib.loads((SOURCE / "blender_manifest.toml").read_text("utf-8"))
name = manifest["name"].replace(" ", "_").lower()
out = DOCS / f"{name}-v{manifest['version']}.zip"
DOCS.mkdir(exist_ok=True)
# the link in the README that can be dragged into Blender
readme = ROOT / "README.md"
text, found = re.subn(rf"{name}-v[\d.]+\.zip(?=\?repository=)", out.name, readme.read_text("utf-8"))
assert found == 1, "install link not found in README.md"
readme.write_text(text, "utf-8", newline="\n")
for old in DOCS.glob("*.zip"):
    old.unlink()
with zipfile.ZipFile(out, "w") as z:
    for p in [*sorted(p for p in SOURCE.iterdir() if p.is_file()), ROOT / "README.md", ROOT / "LICENSE"]:
        info = zipfile.ZipInfo(p.name)  # fixed date: the same files always give the same zip
        info.external_attr = 0o644 << 16
        z.writestr(info, p.read_bytes(), zipfile.ZIP_DEFLATED)

data = out.read_bytes()
entry = manifest | {"archive_url": f"./{out.name}", "archive_size": len(data),
                    "archive_hash": "sha256:" + hashlib.sha256(data).hexdigest()}
index = {"version": "v1", "blocklist": [], "data": [entry]}
(DOCS / "index.json").write_text(json.dumps(index, indent=2) + "\n", "utf-8", newline="\n")
(DOCS / ".nojekyll").touch()
print(out)
