#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebuild zzz_mod_importer/hashdb.json from a checkout of
https://github.com/leotorrez/ZZ-Model-Importer-Assets  (run after game updates).

    python tools/build_db.py path/to/ZZ-Model-Importer-Assets

With full git history available, hashes from earlier game versions are kept too.
"""
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

TOK = {("COLOR", "R8G8B8A8_UNORM"): "C4", ("COLOR", "R32G32B32A32_FLOAT"): "C16",
       ("TEXCOORD", "R16G16_FLOAT"): "T4", ("TEXCOORD", "R32G32_FLOAT"): "T8"}


def layout_of(folder, full):
    for p in sorted(folder.glob(f"{full}*-vb0=*.txt")):
        with open(p, encoding="utf-8", errors="replace") as f:
            head = f.read(8000).split("vertex-data")[0]
        els = re.findall(r"SemanticName: (\w+)\s+SemanticIndex: \d+\s+Format: (\w+)", head)
        toks = [TOK.get(e, "?") for e in els if e[0] in ("COLOR", "TEXCOORD")]
        if toks and "?" not in toks:
            return " ".join(toks)
    return None


def old_versions(root):
    """Yield (path, json) of every historical hash.json."""
    git = ["git", "-C", str(root)]
    log = subprocess.run(git + ["log", "--raw", "--no-abbrev", "--no-renames", "--format=", "--", "*hash.json"],
                         capture_output=True, text=True, check=True).stdout
    want = {}
    for line in log.splitlines():
        m = re.match(r":\d+ \d+ (\w+) (\w+) \w+\t(.+)", line)
        if m:
            for blob in m.group(1, 2):
                if set(blob) != {"0"}:
                    want[blob] = m.group(3)
    out = subprocess.run(git + ["cat-file", "--batch"], input="\n".join(want).encode(),
                         capture_output=True, check=True).stdout
    pos = 0
    while pos < len(out):
        end = out.index(b"\n", pos)
        head = out[pos:end].split()
        pos = end + 1
        if len(head) < 3:
            continue
        size = int(head[2])
        try:
            yield want[head[0].decode()], json.loads(out[pos:pos + size])
        except ValueError:
            pass
        pos += size + 1


def main():
    root = Path(sys.argv[1])
    comps, textures = {}, collections.defaultdict(list)

    def add(folder, data, current):
        char = folder.name
        for c in data:
            key = (char, c["component_name"])
            if not current and key not in comps:
                continue
            full = char + c["component_name"]
            e = comps.setdefault(key, {"char": char, "name": c["component_name"], "vb": [], "ib": [],
                                       "parts": list(zip(c["object_classifications"], c["object_indexes"])),
                                       "layout": layout_of(folder, full)})
            for k in ("draw_vb", "position_vb", "blend_vb", "texcoord_vb"):
                if c.get(k) and c[k] not in e["vb"]:
                    e["vb"].append(c[k])
            if c.get("ib") and c["ib"] not in e["ib"]:
                e["ib"].append(c["ib"])
            for cls, texs in zip(c["object_classifications"], c["texture_hashes"]):
                for kind, _, h in texs:
                    if [full + cls, kind] not in textures[h]:
                        textures[h].append([full + cls, kind])

    for p in sorted(root.rglob("hash.json")):
        add(p.parent, json.loads(p.read_text("utf-8")), True)
    now = sum(len(c["vb"]) + len(c["ib"]) for c in comps.values())
    try:
        for path, data in old_versions(root):
            add(root / Path(path).parent, data, False)
    except (subprocess.CalledProcessError, KeyError, TypeError) as e:
        print("history skipped:", e)
    total = sum(len(c["vb"]) + len(c["ib"]) for c in comps.values())
    comps = [c for c in comps.values() if c["ib"] or c["vb"]]
    out = Path(__file__).parent.parent / "zzz_mod_importer" / "hashdb.json"
    # textures shared by many parts identify nothing
    tex = {h: v for h, v in sorted(textures.items()) if len(v) <= 4}
    out.write_text(json.dumps({"components": comps, "textures": tex}, separators=(",", ":")))
    print(f"{len(comps)} components, {now} current + {total - now} older hashes, "
          f"{len(tex)} textures, {sum(1 for c in comps if c['layout'])} layouts, {out.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
