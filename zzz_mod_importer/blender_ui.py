# SPDX-License-Identifier: GPL-3.0-or-later
import time

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from .analyze import analyze
from .build import build


class IMPORT_OT_zzz_mod(bpy.types.Operator, ImportHelper):
    """Import a finished Zenless Zone Zero mod (pick the mod's .ini file)"""
    bl_idname = "import_scene.zzz_mod"
    bl_label = "Import ZZZ Mod"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".ini"
    filter_glob: StringProperty(default="*.ini", options={"HIDDEN"})

    variants: EnumProperty(
        name="Toggles",
        items=[("ALL", "Everything", "Import every outfit/toggle; the ones that are off by default are hidden"),
               ("DEFAULT", "Default look only", "Import only what is visible when the mod loads")],
        default="ALL")
    textures: BoolProperty(name="Load textures", default=True)
    merge: BoolProperty(
        name="Merge seam vertices", default=False,
        description="Weld vertices split along UV seams. Easier to edit, but not a 1:1 copy")
    layout_override: StringProperty(
        name="UV layout",
        description="Only if UVs look scrambled. Texcoord fields in order, "
                    "e.g. 'C4 T4 T8 T4' (C4 = colour, T4 = half UV, T8 = float UV)")

    def execute(self, context):
        start = time.time()
        try:
            result = analyze(self.filepath, self.variants == "ALL", self.layout_override)
        except (OSError, ValueError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        for note in result.notes:
            print("[ZZZ Mod Importer]", note)
        for w in result.warnings:
            self.report({"WARNING"}, w)
        if not result.meshes:
            self.report({"ERROR"}, result.warnings[-1] if result.warnings else "Nothing to import")
            return {"CANCELLED"}
        objs = build(context, result, self.filepath, self.textures, self.merge)
        hidden = sum(not m.active for m in result.meshes)
        self.report({"INFO"}, f"{result.character}: {len(objs)} objects"
                    + (f" ({hidden} hidden toggles)" if hidden else "")
                    + f" in {time.time() - start:.1f}s")
        return {"FINISHED"}


classes = [IMPORT_OT_zzz_mod]

if hasattr(bpy.types, "FileHandler"):  # Blender 4.1+: drag & drop
    class IMPORT_FH_zzz_mod(bpy.types.FileHandler):
        bl_idname = "IMPORT_FH_zzz_mod"
        bl_label = "ZZZ Mod"
        bl_import_operator = "import_scene.zzz_mod"
        bl_file_extensions = ".ini"

        @classmethod
        def poll_drop(cls, context):
            return context.area and context.area.type == "VIEW_3D"

    classes.append(IMPORT_FH_zzz_mod)


def menu(self, context):
    self.layout.operator(IMPORT_OT_zzz_mod.bl_idname, text="ZZZ Mod (.ini)")


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(menu)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
