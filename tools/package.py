# SPDX-License-Identifier: GPL-3.0-or-later
"""python tools/package.py     builds dist/migoto_mod_importer.zip, which Blender can install"""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "migoto_mod_importer"

out = ROOT / "dist" / f"{NAME}.zip"
out.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for p in sorted((ROOT / NAME).iterdir()):
        if p.is_file():
            z.write(p, f"{NAME}/{p.name}")
    for name in ("README.md", "LICENSE"):
        z.write(ROOT / name, f"{NAME}/{name}")
print(out)
