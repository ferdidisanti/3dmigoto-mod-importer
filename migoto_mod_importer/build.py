# SPDX-License-Identifier: GPL-3.0-or-later
"""Creates Blender objects from analyzed meshes.

Conventions match the exporter of each game, with its default settings, so the
result can be exported again:
  XXMI Tools (ZZZ, Genshin, Star Rail, Honkai Impact 3rd): X mirrored, V flipped,
    and the custom properties it reads; all but ZZZ are turned upright by the object
  WWMI Tools (Wuthering Waves): 1/100 size, turned 180 degrees around Z, not mirrored
  EFMI Tools (Endfield): as stored in the game
EFF mods (Endfield) are shown like in the game: X mirrored, V flipped
"""
import math
import re
from pathlib import Path

import bpy
import numpy as np


def _split_shared_faces(faces):
    """Blender deletes faces using the same vertices (inner/outer cloth layers
    are often built that way). Give repeats their own vertices.
    Returns (faces, source vertex of each vertex)."""
    n = int(faces.max()) + 1
    source = np.arange(n)
    ok = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    faces = faces[ok].copy()
    _, first = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
    repeat = np.setdiff1d(np.arange(len(faces)), first)
    if len(repeat):
        source = np.concatenate([source, faces[repeat].ravel()])
        faces[repeat] = n + np.arange(len(repeat) * 3).reshape(-1, 3)
    return faces, source


def _props(obj, layout, stride, verts, indices):
    obj["3DMigoto:VBLayout"] = layout
    obj["3DMigoto:Topology"] = "trianglelist"
    obj["3DMigoto:VB0Stride"] = stride
    obj["3DMigoto:FirstVertex"] = 0
    obj["3DMigoto:VertexCount"] = verts
    obj["3DMigoto:FlipWinding"] = False
    obj["3DMigoto:FlipNormal"] = False
    obj["3DMigoto:FlipMesh"] = True
    obj["3DMigoto:IBFormat"] = "DXGI_FORMAT_R32_UINT"
    obj["3DMigoto:FirstIndex"] = 0
    obj["3DMigoto:IndexCount"] = indices
    for uv in obj.data.uv_layers:
        obj["3DMigoto:" + uv.name] = {"flip_v": True}


def _weights(obj, weights, indices, count, source, names=None):
    vgs = [obj.vertex_groups.new(name=n) for n in names or map(str, range(count))]
    w, idx = weights[source], indices[source]
    vert = np.repeat(np.arange(len(w)), w.shape[1])
    w, idx = w.ravel(), idx.ravel()
    keep = w > 0
    # equal weights on one bone are added in a single call
    order = np.lexsort((w[keep], idx[keep]))
    vert, w, idx = vert[keep][order], w[keep][order], idx[keep][order]
    if not len(w):
        return
    cuts = np.flatnonzero((np.diff(idx) != 0) | (np.diff(w) != 0)) + 1
    for vs, a in zip(np.split(vert, cuts), np.concatenate([[0], cuts])):
        # ADD: exporters sometimes list a bone twice for one vertex
        vgs[idx[a]].add(vs.tolist(), float(w[a]), "ADD")


def _axes(game, mirror):
    """(factor per axis, whether triangles must be turned around)"""
    if game.family == "wwmi":
        return np.array((1 if mirror else -1, -1, 1), np.float32), not mirror
    if game.family == "efmi":
        return np.array((-1 if mirror else 1, 1, 1), np.float32), mirror
    return np.array((-1, 1, 1), np.float32), True


def _mesh(name, m, game, mirror=False):
    faces, source = _split_shared_faces(m.faces)
    axes, turn = _axes(game, mirror)
    scale = 0.01 if game.family == "wwmi" else 1.0
    pos = np.nan_to_num(m.positions[source]) * axes * scale
    corners = (faces[:, ::-1] if turn else faces).ravel()

    mesh = bpy.data.meshes.new(name)
    mesh.vertices.add(len(pos))
    mesh.vertices.foreach_set("co", pos.astype(np.float32).ravel())
    mesh.loops.add(len(corners))
    mesh.loops.foreach_set("vertex_index", corners.astype(np.int32))
    mesh.polygons.add(len(faces))
    mesh.polygons.foreach_set("loop_start", np.arange(0, len(corners), 3, dtype=np.int32))
    mesh.polygons.foreach_set("use_smooth", np.ones(len(faces), bool))
    mesh.update(calc_edges=True)

    for sem, _, data in m.texcoord:
        per_corner = np.nan_to_num(data[source][corners])
        if sem.startswith("COLOR"):
            if per_corner.shape[1] < 4:
                per_corner = np.pad(per_corner, ((0, 0), (0, 4 - per_corner.shape[1])))
            attr = mesh.color_attributes.new(name=sem, type="FLOAT_COLOR", domain="CORNER")
            attr.data.foreach_set("color", per_corner.ravel())
        else:
            for k, suffix in enumerate((".xy", ".zw")[:per_corner.shape[1] // 2]):
                layer = mesh.uv_layers.new(name=sem + suffix, do_init=False)
                uv = np.column_stack([per_corner[:, 2 * k], 1.0 - per_corner[:, 2 * k + 1]])
                layer.data.foreach_set("uv", uv.astype(np.float32).ravel())
    if mesh.uv_layers:
        mesh.uv_layers.active_index = 0
        mesh.uv_layers[0].active_render = True

    obj = bpy.data.objects.new(name, mesh)
    if m.weights is not None:
        _weights(obj, m.weights, m.indices, m.group_count, source, m.bone_names)
    mesh.validate(clean_customdata=False)
    if m.normals is not None:
        mesh.normals_split_custom_set_from_vertices(np.nan_to_num(m.normals[source] * axes).tolist())
    if m.layout:
        _props(obj, m.layout, m.stride, len(pos), len(corners))
    if game.y_up:
        obj.rotation_euler = (math.pi / 2, 0, 0)
    _shapekeys(obj, m, pos, source, axes * scale)
    return obj


def _shapekeys(obj, m, pos, source, axes):
    if not m.shapekeys:
        return
    obj.shape_key_add(name="Basis")
    delta = np.zeros((len(m.positions), 3), np.float32)
    for number, (verts, move) in m.shapekeys.items():
        delta[:] = 0
        delta[verts] = np.nan_to_num(move)
        key = obj.shape_key_add(name=number if isinstance(number, str) else f"Deform {number}")
        key.data.foreach_set("co", (pos + delta[source] * axes).astype(np.float32).ravel())
        key.value = m.shape_values.get(number, 0.0)
    obj.active_shape_key_index = 0


def _material(part, textures, cache):
    key = tuple(sorted((k, str(v)) for k, v in textures.items()))
    if key in cache:
        return cache[key]
    mat = cache[key] = bpy.data.materials.new(part)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    for i, (kind, path) in enumerate(sorted(textures.items(), key=lambda t: t[0] != "Diffuse")):
        try:
            img = bpy.data.images.load(str(path), check_existing=True)
        except RuntimeError as e:
            print("[3DMigoto Mod Importer] cannot load", path, e)
            continue
        img.alpha_mode = "CHANNEL_PACKED"  # alpha is a mask, not opacity
        if kind != "Diffuse":
            img.colorspace_settings.name = "Non-Color"
        node = nodes.new("ShaderNodeTexImage")
        node.name = node.label = kind
        node.image = img
        node.location = (-400, 300 - 280 * i)
        if kind == "Diffuse" and bsdf:
            links.new(bsdf.inputs["Base Color"], node.outputs["Color"])
            nodes.active = node  # shown in Solid > Texture view
    if bsdf:
        bsdf.inputs["Roughness"].default_value = 1.0
    return mat


def _armature(context, name, rig, collection, axes):
    """The skeleton of an EFF mod. Bones start at the real joints and point at the
    next one, which is easier to pose than the game's own bone axes."""
    data = bpy.data.armatures.new(name)
    data.display_type = "STICK"
    obj = bpy.data.objects.new(name, data)
    collection.objects.link(obj)
    head = {path: np.asarray(pos) * axes for path, (_, _, pos) in rig.items()}
    children, below = {}, dict.fromkeys(rig, 0)
    for path, (_, parent, _) in reversed(rig.items()):  # children come before parents
        if parent:
            children.setdefault(parent, []).append(path)
            below[parent] += below[path] + 1
    way = {}
    with context.temp_override(object=obj, active_object=obj, selected_objects=[obj],
                               selected_editable_objects=[obj]):
        context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        for path, (bone, parent, _) in rig.items():
            b = data.edit_bones.new(bone)
            far = [c for c in children.get(path, ()) if np.linalg.norm(head[c] - head[path]) > 0.01]
            if far:
                way[path] = head[max(far, key=lambda c: below[c])] - head[path]
            else:
                on = way.get(parent, np.array((0, 0, 0.05)))
                way[path] = on / np.linalg.norm(on) * min(0.05, np.linalg.norm(on))
            b.head, b.tail = head[path], head[path] + way[path]
            if parent:
                b.parent = data.edit_bones[rig[parent][0]]
        bpy.ops.object.mode_set(mode="OBJECT")
    return obj


def _clean(text):
    return re.sub(r"\s+", " ", text).strip()[:50]


def build(context, result, ini_path, textures=True, merge=False, mirror=False, parent=None, armature=True):
    game = result.game
    tag = game.key.upper()
    root = bpy.data.collections.new(f"{tag} {result.character} - {Path(ini_path).parent.name}"[:60])
    (parent or context.scene.collection).children.link(root)
    # WWMI/EFMI Tools find objects by "Component N" in the name, in one collection
    flat = game.family != "xxmi"
    parts, variants, mains, materials, made = {}, {}, set(), {}, []

    def part_collection(part):
        if flat:
            return root
        if part not in parts:
            parts[part] = bpy.data.collections.new(part)
            root.children.link(parts[part])
        return parts[part]

    rigs = {name: _armature(context, name, rig, root, _axes(game, mirror)[0])
            for name, rig in result.rigs.items()} if armature else {}

    for m in result.meshes:  # visible ones come first
        if m.active and m.part not in mains:
            # XXMI Tools wants exactly one object named like the part ...
            mains.add(m.part)
            name = m.part
        else:
            # ... and everything else in the part's collection under other names
            extra = _clean(m.label) or _clean(m.condition) or "piece"
            if flat and not extra.lower().startswith(m.part.lower()):
                extra = f"{m.part} {extra}"
            elif not flat and extra.lower().startswith(m.component.lower()):
                extra = "piece " + extra
            name = f"{extra} [{_clean(m.variant)}]" if m.variant else extra
        obj = _mesh(name, m, game, mirror)
        if m.variant:
            if m.variant not in variants:
                variants[m.variant] = bpy.data.collections.new(f"Variant {m.variant}"[:60])
                root.children.link(variants[m.variant])
            variants[m.variant].objects.link(obj)
        else:
            part_collection(m.part).objects.link(obj)
        if m.condition:
            obj["Mod:Condition"] = m.condition
        if textures and m.textures:
            obj.data.materials.append(_material(m.part, m.textures, materials))
        if merge:
            _weld(context, obj)
        if m.rig in rigs:
            obj.parent = rigs[m.rig]
            obj.modifiers.new("Armature", "ARMATURE").object = rigs[m.rig]
        if not m.active:
            obj.hide_set(True)
            obj.hide_render = True
        made.append(obj)

    for part, _, layout, stride in result.placeholders:
        # an empty mesh keeps "this part was removed" when exporting again
        obj = bpy.data.objects.new(part, bpy.data.meshes.new(part))
        part_collection(part).objects.link(obj)
        _props(obj, layout, stride, 0, 0)
        if game.y_up:
            obj.rotation_euler = (math.pi / 2, 0, 0)
    return root, made


def _weld(context, obj):
    if obj.data.shape_keys:
        return  # merging would tear the shape keys apart
    with context.temp_override(object=obj, active_object=obj, selected_objects=[obj],
                               selected_editable_objects=[obj]):
        context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.remove_doubles(threshold=1e-5, use_sharp_edge_from_normals=True)
        bpy.ops.object.mode_set(mode="OBJECT")
