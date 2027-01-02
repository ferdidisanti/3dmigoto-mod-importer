# 3DMigoto Mod Importer

A Blender add-on that opens **finished** 3DMigoto mods, and Endfield mods made for EFF: mesh, UVs, vertex colours, normals,
bone weights, textures and toggles. Blender 4.2 or newer.

| Game | Tested on |
|---|---|
| Zenless Zone Zero | real mods; 10 characters exported again with XXMI Tools without a difference |
| Genshin Impact | over 100 real mod files; 8 models exported again with XXMI Tools |
| Wuthering Waves | 7 real mods; 3 models exported again with WWMI Tools, shape keys included |
| Honkai: Star Rail | 8 real mods; 7 models exported again with XXMI Tools |
| Honkai Impact 3rd | 6 real mods; usually recognised as Genshin, which has the same format |
| Arknights: Endfield | 5 real EFMI mods, one test model made with EFMI Tools; 4 real EFF mods (`.effres`) |

## Install

If you have version 0.3.0 or older, remove it first in `Edit > Preferences > Add-ons`.

**With updates:** drag this link into the Blender window:
**[3DMigoto Mod Importer](https://ferdidisanti.github.io/3dmigoto-mod-importer/3dmigoto_mod_importer-v0.3.1.zip?repository=.%2Findex.json&blender_version_min=4.2.0)**.
The first time, Blender asks to add the repository. Accept, then drag the link in again to install.

Or by hand: `Edit > Preferences > Get Extensions > Repositories > + > Add Remote Repository...`,
enter `https://ferdidisanti.github.io/3dmigoto-mod-importer/index.json`, then search for *3DMigoto* and click `Install`.

Later versions show up in `Get Extensions`.

**Without updates:** download the `.zip` from the [latest release](https://github.com/ferdidisanti/3dmigoto-mod-importer/releases/latest)
and drag the file into the Blender window. Or pick it in `Edit > Preferences > Get Extensions`, menu in the
top right corner, `Install from Disk...`.

Then use `File > Import > 3DMigoto Mod (.ini, .zip, .7z, .rar)` and pick the downloaded file, or drag it into the 3D view.

An archive is unpacked into a folder next to it, because Blender keeps using the textures there.
Programs and scripts in it are left out. If a pack has a master `.ini`
(`Master....ini`, `merged.ini`), pick that one: it brings all outfits.

| Archive | What it needs |
|---|---|
| `.zip`, `.7z` | nothing |
| `.rar` | an unpacker, because RAR is a closed format: the `tar` of Windows or macOS, 7-Zip, or WinRAR/unrar. The add-on finds it by itself. On Linux install `libarchive-tools` or `unrar`. |

Archives with a password have to be unpacked by hand. RAR was tested on Linux only; if Windows' own
`tar` is too old for it, install [7-Zip](https://www.7-zip.org).

| Option | Meaning |
|---|---|
| Game | *Detect* recognises the game from the mod. Choose it yourself if the add-on says "Unknown game". |
| Toggles | *Everything* also imports outfits/parts that are off by default, hidden (click the eye in the Outliner). |
| Merge seam vertices | Easier editing; off = exact copy. |
| Mirror | Wuthering Waves / Endfield only: the same switch as in WWMI Tools and EFMI Tools. |
| Armature | EFF mods only: also create the skeleton, so the model can be posed. |
| UV layout | Only if the UVs look scrambled, e.g. `C4 T8 T4 T4`. |

## Put it back in the game

Objects carry the names and properties the usual exporter expects:
[XXMI Tools](https://github.com/leotorrez/XXMITools) for ZZZ, Genshin, Star Rail and Honkai Impact 3rd,
[WWMI Tools](https://github.com/SpectrumQT/WWMI-Tools) for Wuthering Waves,
[EFMI Tools](https://github.com/SpectrumQT/EFMI-Tools) for Endfield. For ZZZ:

1. Download the character's folder from [ZZ-Model-Importer-Assets](https://github.com/leotorrez/ZZ-Model-Importer-Assets) (it has `hash.json`).
2. Edit the meshes. Keep the object names (`AnbyBodyA`), the vertex group numbers and the `TEXCOORD*.xy` / `COLOR` layers.
   New pieces go in the collection named like the part.
3. Export with XXMI Tools, game *Zenless Zone Zero*, using that folder as the dump folder.

Genshin and Star Rail work the same with their own asset repositories. For Wuthering Waves, take the
character's folder from [WWMI-Assets](https://github.com/SpectrumQT/WWMI-Assets) as the object source
folder; the collection of the import is the component collection.

The export is a new, plain mod: toggle keys and custom shaders in the old `.ini` are not carried over.

Endfield mods for **EFF** are for looking, posing and taking apart. To change one and put it back in the
game, use the importer of [EFF Blender](https://github.com/ssice-a/EFF-blender), which its exporter needs.

## How a mod works

3DMigoto is a fake `d3d11.dll` between the game and DirectX. It hashes every buffer and texture the
game uses; when a hash matches a `[TextureOverride]` in an `.ini`, it runs that section.

| File | Contents (ZZZ) |
|---|---|
| `*Position.buf` | 40 bytes/vertex: position, normal, tangent |
| `*Blend.buf` | usually 32 bytes/vertex: 4 weights, 4 bone numbers |
| `*Texcoord.buf` | vertex colour and 1-6 UV maps, **layout not stored anywhere in the mod** |
| `*.ib` | triangles; `drawindexed = count, start, base` draws a piece of it |
| `*.dds` | textures |

Blender cannot open these because they are bare numbers without a description. The add-on:

1. runs the `.ini` like 3DMigoto would (`if`, variables, `run`, namespaces) to learn which buffers belong together and which pieces are toggles;
2. finds the Texcoord layout from a table of game hashes, else from the stride, checked against the data;
3. converts to the coordinate conventions of XXMI Tools.

## Not possible / not included

- Bones have numbers, not names, and there is no armature: 3DMigoto mods do not contain a skeleton. EFF mods do.
- Parts the mod does not replace (often the face) are not in its files.
- Texture-only mods contain no model.
- Shape keys are imported for Wuthering Waves and EFF only. Other shader animation is ignored; you get the base mesh.
- EFF effects, physics, animations and material settings are not imported. Mods for EFF 1 (no `format=3`) do not open.
- Azur Promilia and other games are not supported.

## Development

`python tools/package.py` builds the extension and its online repository in `docs/`. The version is in `blender_manifest.toml`.
`python -m unittest discover tests` (needs numpy; Blender tests need `pip install bpy`).
After a game update, rebuild the hash table from checkouts of the asset repositories:
see the top of `tools/build_db.py`.

Ask the mod's author before publishing anything based on their work.

License: GPL-3.0-or-later. `hashdb.json` is derived from the public asset repositories of the
GIMI, SRMI, HIMI, ZZMI and WWMI projects.
