# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender add-on: open finished 3DMigoto / XXMI mods."""

try:
    import bpy  # noqa: F401
except ImportError:  # the analyzer also works without Blender
    def register():
        pass

    unregister = register
else:
    from .blender_ui import register, unregister  # noqa: F401
