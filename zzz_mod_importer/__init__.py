# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender add-on: open finished Zenless Zone Zero (3DMigoto / ZZMI) mods."""
bl_info = {
    "name": "ZZZ Mod Importer (3DMigoto / ZZMI)",
    "author": "ferdidisanti",
    "version": (0, 0, 0),
    "blender": (3, 6, 0),
    "location": "File > Import > ZZZ Mod (.ini)",
    "description": "Turns a finished Zenless Zone Zero mod back into editable meshes",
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
