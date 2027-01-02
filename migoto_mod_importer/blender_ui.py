# SPDX-License-Identifier: GPL-3.0-or-later
import time
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from .analyze import analyze
from .archive import MAX_INIS, find_inis
from .build import build
from .games import GAMES


class IMPORT_OT_migoto_mod(bpy.types.Operator, ImportHelper):
    """Import a finished 3DMigoto/XXMI mod (pick the mod's .ini, or the .zip, .7z or .rar you downloaded)"""
    bl_idname = "import_scene.migoto_mod"
    bl_label = "Import 3DMigoto Mod"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".ini"
    filter_glob: StringProperty(default="*.ini;*.zip;*.7z;*.rar", options={"HIDDEN"})

    game: EnumProperty(
        name="Game",
        items=[("AUTO", "Detect", "Recognise the game from the mod")]
        + [(g.key.upper(), g.label, "") for g in GAMES.values()],
        default="AUTO")
    variants: EnumProperty(
        name="Toggles",
        items=[("ALL", "Everything", "Import every outfit/toggle; the ones that are off by default are hidden"),
               ("DEFAULT", "Default look only", "Import only what is visible when the mod loads")],
        default="ALL")
    textures: BoolProperty(name="Load textures", default=True)
    merge: BoolProperty(
        name="Merge seam vertices", default=False,
        description="Weld vertices split along UV seams. Easier to edit, but not a 1:1 copy")
    mirror: BoolProperty(
        name="Mirror (WuWa, Endfield)", default=False,
        description="Show left and right like in the game. If you export again, "
                    "also turn on Mirror Mesh in WWMI Tools / EFMI Tools")
    armature: BoolProperty(
        name="Armature (EFF mods)", default=True,
        description="Also create the skeleton. Only Endfield mods made for EFF contain one")
    layout_override: StringProperty(
        name="UV layout",
        description="Only if UVs look scrambled. Texcoord fields in order, "
                    "e.g. 'C4 T4 T8 T4' (C4 = colour, T4 = half UV, T8 = float UV)")

    def execute(self, context):
        start = time.time()
        window = context.window_manager
        try:
            inis = find_inis(self.filepath)
        except (OSError, ValueError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        single = len(inis) == 1
        if len(inis) > MAX_INIS:
            self.report({"WARNING"}, f"This pack has {len(inis)} inis, only the first {MAX_INIS} were read. "
                                     "Open the others one by one")
        parent, done, shown, count, hidden, names, problems = None, set(), set(), 0, 0, [], []
        window.progress_begin(0, len(inis))
        for number, path in enumerate(inis[:MAX_INIS]):
            window.progress_update(number)
            if path.resolve() in done:
                continue  # came in through its master ini
            try:
                result = analyze(path, self.variants == "ALL", self.layout_override,
                                 "" if self.game == "AUTO" else self.game.lower())
            except (OSError, ValueError) as e:
                problems.append(f"{path.name}: {e}")
                continue
            for note in result.notes:
                print("[3DMigoto Mod Importer]", path.name, note)
            if not result.meshes:
                problems += [f"{path.name}: {w}" for w in result.warnings[-1:]]
                continue
            for w in result.warnings:
                self.report({"WARNING"}, w if single else f"{path.parent.name}: {w}")
            done.update(p.resolve() for p in result.children)
            if parent is None and not single:
                parent = bpy.data.collections.new(Path(self.filepath).stem[:60])
                context.scene.collection.children.link(parent)
            root, objs = build(context, result, path, self.textures, self.merge, self.mirror, parent, self.armature)
            if result.hashes & shown:
                # another outfit for the same body: keep it out of the way
                _layer(context.view_layer.layer_collection, root).hide_viewport = True
                root.hide_render = True
            shown |= result.hashes
            count += len(objs)
            hidden += sum(not m.active for m in result.meshes)
            names.append(f"{result.character} ({result.game.label})")
        window.progress_end()
        if not count:
            if single and problems:
                problems = [p.split(": ", 1)[1] for p in problems]
            self.report({"ERROR"}, problems[0] if len(problems) == 1 else
                        "No 3D model in this mod. " + " | ".join(problems[:3]))
            return {"CANCELLED"}
        for p in problems:
            print("[3DMigoto Mod Importer]", p)
        self.report({"INFO"}, ", ".join(dict.fromkeys(names)) + f": {count} objects"
                    + (f" ({hidden} hidden toggles)" if hidden else "")
                    + f" in {time.time() - start:.1f}s")
        return {"FINISHED"}


def _layer(layer, collection):
    if layer.collection == collection:
        return layer
    return next((x for x in (_layer(c, collection) for c in layer.children) if x), None)


class IMPORT_FH_migoto_mod(bpy.types.FileHandler):
    """Drag and drop an .ini, .zip, .7z or .rar into the 3D view"""
    bl_idname = "IMPORT_FH_migoto_mod"
    bl_label = "3DMigoto Mod"
    bl_import_operator = "import_scene.migoto_mod"
    bl_file_extensions = ".ini;.zip;.7z;.rar"

    @classmethod
    def poll_drop(cls, context):
        return context.area and context.area.type == "VIEW_3D"


classes = (IMPORT_OT_migoto_mod, IMPORT_FH_migoto_mod)


def menu(self, context):
    self.layout.operator(IMPORT_OT_migoto_mod.bl_idname, text="3DMigoto Mod (.ini, .zip, .7z, .rar)")


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(menu)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
