# Changelog

## 0.3.0

- Open Endfield mods made for the EFF loader (`.effres`), with bone names, armature and shape keys.
- Open `.7z` files directly, and `.rar` files with the unpacker of the system.
- Load textures of Wuthering Waves mods that use RabbitFX.
- Fix names that changed between imports when several weapons share a hash.
- Fix a crash on models without normals.

## 0.2.1

- Fix missing textures and wrong object names in Endfield mods.
- Do not import the simplified far-away copies of Endfield models.
- Read bones of rigid Endfield parts.
- Explain that mods for the EFF loader are not supported.

## 0.2.0

- Support Genshin Impact, Honkai: Star Rail, Honkai Impact 3rd, Wuthering Waves and Arknights: Endfield.
- Open `.zip` files directly.
- Import all outfits of a pack through its master `.ini`.
- Import shape keys of Wuthering Waves mods.
- Fix textures that were mixed up between the outfits of a merged mod.

## 0.1.0

- Open finished Zenless Zone Zero mods in Blender: meshes, UVs, vertex colours, normals, bone weights and textures.
- Toggles are imported too; parts that are off by default are hidden.
- Imported mods can be exported again with XXMI Tools.
