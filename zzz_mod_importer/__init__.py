# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender add-on: open finished 3DMigoto / XXMI mods."""
bl_info = {
    "name": "3DMigoto Mod Importer (ZZZ, Genshin, HSR, HI3, WuWa, Endfield)",
    "author": "ferdidisanti",
    "version": (0, 3, 0),
    "blender": (4, 2, 0),
    "location": "File > Import > 3DMigoto Mod (.ini, .zip, .7z, .rar)",
    "description": "Turns a finished game mod back into editable meshes",
    "category": "Import-Export",
}

try:
    import bpy  # noqa: F401
except ImportError:  # the analyzer also works without Blender
    def register():
        pass

    unregister = register
else:
    from .blender_ui import register, unregister  # noqa: F401
