# SPDX-License-Identifier: GPL-3.0-or-later
"""Creates Blender objects from analyzed meshes.

Conventions match XXMI Tools' "Zenless Zone Zero" preset (X mirrored, V flipped,
Z up) and the same custom properties are stored, so the result can be exported
again with XXMI Tools.
"""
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


def _weights(obj, weights, indices, count, source):
    vgs = [obj.vertex_groups.new(name=str(i)) for i in range(count)]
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


def _mesh(name, m):
    faces, source = _split_shared_faces(m.faces)
    pos = m.positions[source] * (-1, 1, 1)
    nrm = m.normals[source] * (-1, 1, 1)
    corners = faces[:, ::-1].ravel()  # mirrored, so reverse the winding

    mesh = bpy.data.meshes.new(name)
    mesh.vertices.add(len(pos))
    mesh.vertices.foreach_set("co", pos.astype(np.float32).ravel())
    mesh.loops.add(len(corners))
    mesh.loops.foreach_set("vertex_index", corners.astype(np.int32))
    mesh.polygons.add(len(faces))
    mesh.polygons.foreach_set("loop_start", np.arange(0, len(corners), 3, dtype=np.int32))
    if bpy.app.version < (4, 1):
        mesh.polygons.foreach_set("loop_total", np.full(len(faces), 3, np.int32))
    mesh.polygons.foreach_set("use_smooth", np.ones(len(faces), bool))
    mesh.update(calc_edges=True)

    for sem, _, data in m.texcoord:
        per_corner = np.nan_to_num(data[source][corners])
        if sem == "COLOR":
            attr = mesh.color_attributes.new(name=sem, type="FLOAT_COLOR", domain="CORNER")
            attr.data.foreach_set("color", per_corner.ravel())
        else:
            layer = mesh.uv_layers.new(name=sem + ".xy", do_init=False)
            uv = np.column_stack([per_corner[:, 0], 1.0 - per_corner[:, 1]])
            layer.data.foreach_set("uv", uv.astype(np.float32).ravel())
    if mesh.uv_layers:
        mesh.uv_layers.active_index = 0
        mesh.uv_layers[0].active_render = True

    obj = bpy.data.objects.new(name, mesh)
    if m.weights is not None:
        _weights(obj, m.weights, m.indices, m.group_count, source)
    mesh.validate(clean_customdata=False)
    if bpy.app.version < (4, 1):
        mesh.use_auto_smooth = True
    mesh.normals_split_custom_set_from_vertices(np.nan_to_num(nrm).tolist())
    _props(obj, m.layout, m.stride, len(pos), len(corners))
    return obj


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
            print("[ZZZ Mod Importer] cannot load", path, e)
            continue
        img.alpha_mode = "CHANNEL_PACKED"  # ZZZ alpha is a mask, not opacity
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


def _clean(text):
    return re.sub(r"\s+", " ", text).strip()[:50]


def build(context, result, ini_path, textures=True, merge=False):
    root = bpy.data.collections.new(f"ZZZ {result.character} - {Path(ini_path).parent.name}"[:60])
    context.scene.collection.children.link(root)
    parts, variants, mains, materials, made = {}, {}, set(), {}, []

    def part_collection(part):
        if part not in parts:
            parts[part] = bpy.data.collections.new(part)
            root.children.link(parts[part])
        return parts[part]

    for m in result.meshes:  # visible ones come first
        if m.active and m.part not in mains:
            # XXMI Tools wants exactly one object named like the part ...
            mains.add(m.part)
            name = m.part
        else:
            # ... and everything else in the part's collection under other names
            extra = _clean(m.label) or _clean(m.condition) or "piece"
            if extra.lower().startswith(m.component.lower()):
                extra = "piece " + extra
            name = f"{extra} [{_clean(m.variant)}]" if m.variant else extra
        obj = _mesh(name, m)
        if m.variant:
            if m.variant not in variants:
                variants[m.variant] = bpy.data.collections.new(f"Variant {m.variant}"[:60])
                root.children.link(variants[m.variant])
            variants[m.variant].objects.link(obj)
        else:
            part_collection(m.part).objects.link(obj)
        if m.condition:
            obj["ZZZ:Condition"] = m.condition
        if textures and m.textures:
            obj.data.materials.append(_material(m.part, m.textures, materials))
        if merge:
            _weld(context, obj)
        if not m.active:
            obj.hide_set(True)
            obj.hide_render = True
        made.append(obj)

    for part, _, layout, stride in result.placeholders:
        # an empty mesh keeps "this part was removed" when exporting again
        obj = bpy.data.objects.new(part, bpy.data.meshes.new(part))
        part_collection(part).objects.link(obj)
        _props(obj, layout, stride, 0, 0)
    return made


def _weld(context, obj):
    with context.temp_override(object=obj, active_object=obj, selected_objects=[obj],
                               selected_editable_objects=[obj]):
        context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.remove_doubles(threshold=1e-5, use_sharp_edge_from_normals=True)
        bpy.ops.object.mode_set(mode="OBJECT")
