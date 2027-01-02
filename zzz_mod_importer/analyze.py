# SPDX-License-Identifier: GPL-3.0-or-later
"""Turns a mod .ini into a list of meshes (numpy only, no Blender needed)."""
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import buffers as B
from . import ini as I

TEX_TYPES = ("Diffuse", "NormalMap", "LightMap", "MaterialMap", "GlowMap", "WengineFx")
_SLOTS = {"ps-t3": "Diffuse", "ps-t4": "NormalMap", "ps-t5": "LightMap", "ps-t6": "MaterialMap"}
_SUFFIX = re.compile(r"(?i)[_.\- ]*(vertexlimitraise|vertexlimit|position|texcoord|blend|draw|info|vb\d?|ib)$")


@dataclass
class MeshData:
    part: str                    # XXMI part name, e.g. AnbyBodyA
    component: str               # e.g. AnbyBody
    label: str                   # original object name if the ini kept it
    condition: str               # toggle expression guarding the draw
    variant: str                 # "" for the default look
    active: bool
    positions: np.ndarray
    normals: np.ndarray
    faces: np.ndarray
    weights: np.ndarray | None
    indices: np.ndarray | None
    group_count: int
    texcoord: list               # [(name, token, array)]
    layout: list                 # XXMI "3DMigoto:VBLayout"
    stride: int
    textures: dict               # type -> Path
    from_db: bool


@dataclass
class Result:
    character: str
    meshes: list = field(default_factory=list)
    placeholders: list = field(default_factory=list)  # [(part, component, layout, stride)]
    notes: list = field(default_factory=list)         # human readable log
    warnings: list = field(default_factory=list)


@dataclass
class Group:
    """Vertex buffers of one component."""
    name: str
    comp: dict | None = None
    vbs: list = field(default_factory=list)
    names: set = field(default_factory=set)


class HashDB:
    def __init__(self, path=None):
        path = path or Path(__file__).with_name("hashdb.json")
        data = json.loads(Path(path).read_text("utf-8"))
        self.components = data["components"]
        self.textures = data["textures"]
        self.by_vb, self.by_ib = {}, {}
        for c in self.components:
            for h in c["vb"]:
                self.by_vb.setdefault(h, []).append(c)
            for h in c["ib"]:
                self.by_ib.setdefault(h, []).append(c)

    def vote(self, hashes):
        votes = Counter()
        for h in hashes:
            for ch in {c["char"] for c in self.by_vb.get(h, []) + self.by_ib.get(h, [])}:
                votes[ch] += 1
        return votes

    @staticmethod
    def pick(cands, votes):
        return max(cands, key=lambda c: votes[c["char"]], default=None)


def _strip(name):
    name = re.sub(r"(?i)^(textureoverride|resource)[_ ]*", "", name)
    return _SUFFIX.sub("", name) or name


def _hash(sec):
    return (sec.get("hash") or "").split(";")[0].strip().lower()


def _tex_type(name):
    low = name.lower()
    return next((t for t in TEX_TYPES if t.lower() in low), None)


class Analyzer:
    def __init__(self, ini_path, all_variants=True, layout_override="", db=None):
        self.ini = I.IniFile(ini_path)
        self.all = all_variants
        self.override = " ".join(layout_override.upper().split())
        if self.override and any(t not in B.TOKENS for t in self.override.split()):
            raise ValueError("UV layout override may only use C4, C16, T4 and T8")
        self.db = db or HashDB()
        self.cache = {}
        self.layouts = {}
        self.overrides = [s for s in self.ini.sections
                          if s.name.lower().startswith("textureoverride")]
        self.votes = self.db.vote({_hash(s) for s in self.overrides})
        name = self.votes.most_common(1)[0][0] if self.votes else self.ini.path.stem
        self.res = Result(name)

    def warn(self, msg):
        if msg not in self.res.warnings:
            self.res.warnings.append(msg)

    # ------------------------------------------------------------ gathering

    def run(self):
        defaults = I.default_variables(self.ini)
        combos = list(I.buffer_variants(self.ini, defaults))
        if not self.all:
            combos = combos[:1]
        seen = {}
        for n, combo in enumerate(combos):
            variables = {**defaults, **combo}
            groups, draws = self._execute(variables)
            variant = "" if n == 0 else ", ".join(
                f"{k.rsplit(chr(92), 1)[-1]}={v:g}" for k, v in combo.items() if v != defaults[k])
            for d in draws:
                self._mesh(d, groups, n == 0, variant, seen)
        self._placeholders()
        self._diagnose()
        self.res.meshes.sort(key=lambda m: (not m.active, bool(m.variant)))
        return self.res

    def _execute(self, variables):
        groups, draws = {}, []
        for sec in self.overrides:
            vbs, sec_draws, last = [], [], None
            for draw_type in (1.0, 2.0):  # 1 = skinning pass, 2 = visible draw
                m = I.Machine(self.ini, {**variables, "draw_type": draw_type}, self.all)
                m.run(sec)
                vbs += [v for v in m.vbs.values() if v not in vbs]
                sec_draws = m.draws or sec_draws
                last = m
            if not sec_draws and last.ib is not None:
                sec_draws = [I.Draw(sec, last.ib, -1, 0, 0, True, "", "",
                                    dict(last.textures), dict(last.vbs))]
            if sec_draws:
                draws += sec_draws
            elif vbs:
                comp = self.db.pick(self.db.by_vb.get(_hash(sec), []), self.votes)
                key = (comp["char"] + comp["name"]) if comp else _strip(sec.name)
                # sections of one component may be only partly known to the DB
                named = _strip(sec.name).lower()
                g = groups.get(key) or next(
                    (x for x in groups.values() if named in x.names), None)
                if g is None:
                    g = groups[key] = Group(key, comp)
                g.names.add(named)
                g.comp = g.comp or comp
                g.vbs += [v for v in vbs if v not in g.vbs]
        return groups, draws

    # -------------------------------------------------------------- buffers

    def _load(self, res):
        key = (res.ns, res.name.lower())
        if key not in self.cache:
            raw = None
            try:
                path = self.ini.resource_path(res)
                if path is None:
                    pass
                elif not path.is_file():
                    self.warn(f"Missing file: {path.name}")
                else:
                    raw = B.load_vertices(path, int(res.get("stride") or 0))
            except ValueError as e:
                self.warn(str(e))
            self.cache[key] = raw
        return self.cache[key]

    def _roles(self, vbs):
        """Sort buffers into position/blend/texcoord by content, not by slot."""
        out = {}
        for res in vbs:
            raw = self._load(res)
            if raw is None:
                continue
            low = res.name.lower()
            if "position" in low or ("blend" not in low and "texcoord" not in low
                                     and B.looks_like_position(raw)):
                role = "position" if raw.shape[1] >= 40 else None
            elif "blend" in low or ("texcoord" not in low and B.decode_blend(raw)):
                role = "blend"
            else:
                role = "texcoord"
            if role:
                out.setdefault(role, (res, raw))
        return out

    def _find_group(self, draw, groups, comp, max_index):
        if draw.vbs:
            own = self._roles(draw.vbs.values())
            if "position" in own:
                return Group("own", comp), own
        names = [_strip(draw.section.name).lower(), _strip(draw.ib.name).lower()]

        def rank(g):
            if comp and g.comp is comp:
                return 1000
            return max((len(k) for k in g.names for n in names if n.startswith(k)), default=0)

        fallback = None
        for g in sorted(groups.values(), key=rank, reverse=True):
            roles = self._roles(g.vbs)
            if "position" not in roles:
                continue
            roles.update({k: v for k, v in self._roles(draw.vbs.values()).items()})
            if max_index < len(roles["position"][1]):
                if not rank(g) and len(groups) > 1:
                    self.warn(f"[{draw.section.name}] was matched to '{g.name}' by size only")
                return g, roles
            fallback = fallback or (g, roles)
        return fallback or (None, {})

    # --------------------------------------------------------------- meshes

    def _identify(self, draw):
        h = _hash(draw.section)
        comp = self.db.pick(self.db.by_ib.get(h, []), self.votes)
        base = _strip(draw.section.name)
        if comp:
            first = draw.section.get("match_first_index")
            first = int(first) if first and first.strip().isdigit() else None
            parts = comp["parts"]
            cls = next((c for c, f in parts if f == first), None)
            if cls is None:
                # index offsets shift between game versions: go by letter, then order
                cls = next((c for c, _ in parts if base.lower().endswith(c.lower())), parts[0][0])
            return comp, comp["char"] + comp["name"], comp["char"] + comp["name"] + cls
        return None, re.sub(r"[A-Z]$", "", base), base

    def _mesh(self, draw, groups, default, variant, seen):
        path = None
        try:
            path = self.ini.resource_path(draw.ib)
        except ValueError as e:
            self.warn(str(e))
        if path is None or not path.is_file():
            self.warn(f"Missing index buffer for [{draw.section.name}]")
            return
        if path not in self.cache:
            self.cache[path] = B.load_indices(path, draw.ib.get("format"))
        idx = self.cache[path]
        idx = idx[draw.start:] if draw.count < 0 else idx[draw.start:draw.start + draw.count]
        faces = idx[:len(idx) // 3 * 3].reshape(-1, 3) + draw.base
        if not len(faces):
            return
        comp, comp_name, part = self._identify(draw)
        group, roles = self._find_group(draw, groups, comp, int(faces.max()))
        if "position" not in roles:
            self.warn(f"[{draw.section.name}] has an index buffer but no position buffer")
            return
        key = (path, draw.start, draw.count, draw.base,
               tuple(sorted((r, v[0].ns, v[0].name.lower()) for r, v in roles.items())))
        active = default and draw.active
        if key in seen:
            seen[key].active |= active
            return
        pos_raw = roles["position"][1]
        n = min(len(v[1]) for v in roles.values())
        bad = ((faces >= n) | (faces < 0)).any(axis=1)
        if bad.any():
            self.warn(f"{part}: dropped {int(bad.sum())} triangles that point past the vertex buffer")
            faces = faces[~bad]
            if not len(faces):
                return
        used, inv = np.unique(faces, return_inverse=True)
        faces = inv.reshape(-1, 3)
        pos, nrm, _ = B.decode_position(pos_raw[used])

        layout = [("POSITION", 0, "R32G32B32_FLOAT", 12), ("NORMAL", 0, "R32G32B32_FLOAT", 12),
                  ("TANGENT", 0, "R32G32B32A32_FLOAT", 16)]
        weights = indices = None
        groups_n = 0
        if "blend" in roles:
            decoded = B.decode_blend(roles["blend"][1])
            if decoded:
                w, i, sems = decoded
                live = i[w > 0]
                groups_n = int(live.max()) + 1 if live.size else 0
                weights, indices = w[used], i[used]
                layout += [(s, 0, f, size) for s, f, size in sems]
            else:
                self.warn(f"{comp_name}: blend buffer has an unknown format, no weights imported")

        tex_raw = roles["texcoord"][1] if "texcoord" in roles else (
            pos_raw[:, 40:] if pos_raw.shape[1] > 40 else None)
        texcoord = []
        if tex_raw is not None:
            info = (comp or (group.comp if group else None) or {})
            chosen = self._layout(comp_name, tex_raw, used, faces, info.get("layout"))
            if chosen:
                texcoord = B.decode_texcoord(tex_raw[used], chosen)
                uv = 0
                for tok in chosen.split():
                    sem, _, _, fmt = B.TOKENS[tok]
                    layout.append((sem, uv if sem == "TEXCOORD" else 0, fmt, B.SIZE[tok]))
                    uv += sem == "TEXCOORD"
        else:
            self.warn(f"{comp_name}: no texcoord buffer, so no UVs")

        off, vb = 0, []
        for sem, i_, fmt, size in layout:
            vb.append({"SemanticName": sem, "SemanticIndex": i_, "Format": fmt, "InputSlot": 0,
                       "AlignedByteOffset": off, "InputSlotClass": "per-vertex",
                       "InstanceDataStepRate": 0})
            off += size
        label = re.sub(r"\s*\(\d+\)\s*$", "", draw.label).strip()
        m = MeshData(part, comp_name, label, draw.condition, variant, active, pos, nrm, faces,
                     weights, indices, groups_n, texcoord, vb, off,
                     self._textures(draw, part), comp is not None)
        seen[key] = m
        self.res.meshes.append(m)

    def _layout(self, name, raw, used, faces, known):
        key = (name, raw.shape[1])
        if key not in self.layouts:
            if self.override and B.layout_size(self.override) == raw.shape[1]:
                got = self.override, "manual override"
            else:
                got = B.guess_layout(raw[used], faces[:: max(1, len(faces) // 5000)], known)
            self.layouts[key] = got[0]
            self.res.notes.append(f"{name}: UV stride {raw.shape[1]} -> {got[0]} ({got[1]})")
            if got[0] is None:
                self.warn(f"{name}: cannot decode a texcoord stride of {raw.shape[1]}")
        return self.layouts[key]

    # ------------------------------------------------------------- textures

    def _textures(self, draw, part):
        out = {}
        for slot, res in draw.textures.items():
            kind = _tex_type(slot) or _tex_type(res.name) or _SLOTS.get(slot)
            if kind:
                out.setdefault(kind, res)
        for kind, res in self._hash_textures().get(part, {}).items():
            out.setdefault(kind, res)
        names = [part.lower(), _strip(draw.section.name).lower()]
        for (_, name), res in self.ini.lookup.items():
            kind = _tex_type(name)
            if kind and name.startswith("resource") and kind not in out and \
                    any(name.startswith("resource" + n) for n in names):
                out[kind] = res
        paths = {}
        for kind, res in out.items():
            try:
                p = self.ini.resource_path(res)
            except ValueError as e:
                self.warn(str(e))
                continue
            if p and p.is_file():
                paths[kind] = p
        return paths

    def _hash_textures(self):
        """Mods that replace textures by texture hash: `this = ResourceX`."""
        if not hasattr(self, "_ht"):
            self._ht = {}
            defaults = I.default_variables(self.ini)
            for sec in self.overrides:
                hit = self.db.textures.get(_hash(sec))
                if not hit:
                    continue
                m = I.Machine(self.ini, defaults, False)
                m.run(sec)
                if m.this:
                    for part, kind in hit:
                        self._ht.setdefault(part, {}).setdefault(kind, m.this)
        return self._ht

    # ------------------------------------------------------------ finishing

    def _placeholders(self):
        """Parts the mod removed: XXMI Tools refuses to export if they are absent."""
        have = {m.part for m in self.res.meshes if m.active}
        done = {}
        for m in self.res.meshes:
            done.setdefault(m.component, m)
        for c in self.db.components:
            full = c["char"] + c["name"]
            if full in done and done[full].from_db:
                for cls, _ in c["parts"]:
                    if full + cls not in have:
                        m = done[full]
                        self.res.placeholders.append((full + cls, full, m.layout, m.stride))

    def _diagnose(self):
        if self.res.meshes:
            return
        if any(st[1].startswith("ps-t") or st[1] == "this"
               for s in self.overrides for st in I.walk(s.body)):
            self.warn("This looks like a texture-only mod: it contains no 3D model.")
        elif not self.overrides:
            self.warn("No [TextureOverride...] sections here. Is this the mod's main .ini?")
        else:
            self.warn("No mesh found: this ini never binds both an index and a position buffer.")


def analyze(ini_path, all_variants=True, layout_override="", db=None):
    return Analyzer(ini_path, all_variants, layout_override, db).run()
