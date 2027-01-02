# ZZZ Mod Importer

A Blender add-on that opens **finished** Zenless Zone Zero mods (3DMigoto / ZZMI): mesh, UVs,
vertex colours, normals, bone weights, textures and toggles. Blender 4.2 or newer.

## Install

1. Download `zzz_mod_importer.zip` from the [latest release](https://github.com/ferdidisanti/3dmigoto-mod-importer/releases/latest).
2. Blender: `Edit > Preferences > Add-ons`, menu in the top right corner, `Install from Disk...`, pick that file.
3. Unpack the mod you downloaded (zip/rar/7z).
4. `File > Import > ZZZ Mod (.ini)` and pick the mod's `.ini`, or drag the `.ini` into the 3D view.

| Option | Meaning |
|---|---|
| Toggles | *Everything* also imports outfits/parts that are off by default, hidden (click the eye in the Outliner). |
| Merge seam vertices | Easier editing; off = exact copy. |
| UV layout | Only if the UVs look scrambled, e.g. `C4 T8 T4 T4`. |

## Put it back in the game

Objects carry the names and properties [XXMI Tools](https://github.com/leotorrez/XXMITools) expects.

1. Download the character's folder from [ZZ-Model-Importer-Assets](https://github.com/leotorrez/ZZ-Model-Importer-Assets) (it has `hash.json`).
2. Edit the meshes. Keep the object names (`AnbyBodyA`), the vertex group numbers and the `TEXCOORD*.xy` / `COLOR` layers.
   New pieces go in the collection named like the part.
3. Export with XXMI Tools, game *Zenless Zone Zero*, using that folder as the dump folder.

The export is a new, plain mod: toggle keys and custom shaders in the old `.ini` are not carried over.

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

- Bones have numbers, not names, and there is no armature: mods do not contain a skeleton.
- Parts the mod does not replace (often the face) are not in its files.
- Texture-only mods contain no model.
- Shape-key/compute-shader animation in some mods is ignored; you get the base mesh.
- Other games (Genshin, Wuthering Waves...) are not supported.

## Development

`python tools/package.py` builds the installable zip in `dist/`.
`python -m unittest discover tests` (needs numpy; Blender tests need `pip install bpy`).
After a game update: `python tools/build_db.py <ZZ-Model-Importer-Assets checkout>`.

Ask the mod's author before publishing anything based on their work.

License: GPL-3.0-or-later. `hashdb.json` is derived from ZZ-Model-Importer-Assets (GPL-3.0).
