#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebuild migoto_mod_importer/hashdb.json from checkouts of the asset repositories
(run after game updates; games that are not given keep their current entries).

    python tools/build_db.py zzz=ZZ-Model-Importer-Assets gi=GI-Model-Importer-Assets \\
        sr=SR-Model-Importer-Assets hi3=HI-Model-Importer-Assets ww=WWMI-Assets

https://github.com/leotorrez/ZZ-Model-Importer-Assets
https://github.com/SilentNightSound/GI-Model-Importer-Assets   (also SR-... and HI-...)
https://github.com/SpectrumQT/WWMI-Assets

With full git history available, hashes from earlier game versions are kept too.
"""
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from migoto_mod_importer.buffers import TOKENS  # noqa: E402

OUT = Path(__file__).parent.parent / "migoto_mod_importer" / "hashdb.json"
TOK = {(sem, fmt): t for t, (sem, _, _, fmt) in TOKENS.items()}


def layout_of(folder, full):
    """(layout of Texcoord.buf, layout of the only buffer) - one of them is None"""
    for p in sorted(folder.glob(f"{full}*-vb0=*.txt")):
        with open(p, encoding="utf-8", errors="replace") as f:
            head = f.read(8000).split("vertex-data")[0]
        els = re.findall(r"SemanticName: (\w+)\s+SemanticIndex: \d+\s+Format: (\w+)", head)
        if not els:
            continue
        if any(sem == "BLENDINDICES" for sem, _ in els):
            toks = [TOK.get(e, "?") for e in els if e[0] in ("COLOR", "TEXCOORD")]
            return (" ".join(toks) if toks and "?" not in toks else None), None
        toks = [TOK.get(e, "?") for e in els]
        return None, (" ".join(toks) if "?" not in toks else None)
    return None, None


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


def xxmi(game, root):
    comps, textures = {}, collections.defaultdict(list)

    def add(folder, data, current):
        char = folder.name
        for c in data:
            key = (char, c["component_name"])
            if not current and key not in comps:
                continue
            full = char + c["component_name"]
            if key not in comps:
                layout, static = layout_of(folder, full)
                comps[key] = {"game": game, "char": char, "name": c["component_name"], "vb": [], "ib": [],
                              "parts": list(zip(c["object_classifications"], c["object_indexes"])),
                              "layout": layout, **({"static": static} if static else {})}
            e = comps[key]
            for k in ("draw_vb", "position_vb", "blend_vb", "texcoord_vb"):
                if c.get(k) and c[k] not in e["vb"]:
                    e["vb"].append(c[k])
            if c.get("ib") and c["ib"] not in e["ib"]:
                e["ib"].append(c["ib"])
            for cls, texs in zip(c["object_classifications"], c.get("texture_hashes", [])):
                for kind, _, h in texs:
                    if [full + cls, kind] not in textures[h]:
                        textures[h].append([full + cls, kind])

    for p in sorted(root.rglob("hash.json")):
        add(p.parent, json.loads(p.read_text("utf-8")), True)
    now = sum(len(c["vb"]) + len(c["ib"]) for c in comps.values())
    try:
        for path, data in old_versions(root):
            try:
                add(root / Path(path).parent, data, False)
            except (KeyError, TypeError, ValueError, AttributeError):
                pass  # early hash.json files had another structure
    except (subprocess.CalledProcessError, ValueError) as e:
        print("history skipped:", e)
    total = sum(len(c["vb"]) + len(c["ib"]) for c in comps.values())
    print(f"{game}: {len(comps)} components, {now} current + {total - now} older hashes")
    return [c for c in comps.values() if c["ib"] or c["vb"]], textures


def wwmi(game, root):
    comps = []
    for p in sorted(root.rglob("Metadata.json")):
        h = json.loads(p.read_text("utf-8")).get("vb0_hash")
        if h:
            comps.append({"game": game, "char": p.parent.name, "name": "", "vb": [h], "ib": [],
                          "parts": [["", 0]], "layout": None})
    print(f"{game}: {len(comps)} objects")
    return comps, {}


def main():
    db = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {"components": [], "textures": {}}
    for arg in sys.argv[1:]:
        game, root = arg.split("=", 1)
        comps, textures = (wwmi if game == "ww" else xxmi)(game, Path(root))
        db["components"] = [c for c in db["components"] if c["game"] != game] + comps
        # textures shared by many parts identify nothing
        new = {f"{game}:{h}": v for h, v in sorted(textures.items()) if len(v) <= 4}
        db["textures"] = {k: v for k, v in db["textures"].items() if not k.startswith(game + ":")} | new
    OUT.write_text(json.dumps(db, separators=(",", ":")))
    print(f"{len(db['components'])} components, {len(db['textures'])} textures, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
