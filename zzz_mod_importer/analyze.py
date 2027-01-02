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
from .games import GAMES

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
    layout: list                 # XXMI "3DMigoto:VBLayout" (empty for WWMI/EFMI)
    stride: int
    textures: dict               # type -> Path
    from_db: bool
    shapekeys: dict = field(default_factory=dict)  # number or name -> (vertices, deltas)
    shape_values: dict = field(default_factory=dict)  # name -> value in the default look
    bone_names: list | None = None                    # only EFF mods know them
    rig: str = ""                                     # key in Result.rigs


@dataclass
class Result:
    character: str
    game: object = None                               # games.Game
    hashes: set = field(default_factory=set)          # game meshes it replaces
    children: list = field(default_factory=list)      # inis imported through this one
    meshes: list = field(default_factory=list)
    placeholders: list = field(default_factory=list)  # [(part, component, layout, stride)]
    notes: list = field(default_factory=list)         # human readable log
    warnings: list = field(default_factory=list)
    rigs: dict = field(default_factory=dict)          # name -> {path: (bone name, parent path, position)}


@dataclass
class Group:
    """Vertex buffers of one component."""
    name: str
    comp: dict | None = None
    vbs: list = field(default_factory=list)
    names: set = field(default_factory=set)


class HashDB:
    _shared = None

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

    @classmethod
    def shared(cls):
        cls._shared = cls._shared or cls()
        return cls._shared

    def vote(self, hashes, key="char", game=None):
        votes = Counter()
        for h in hashes:
            for v in sorted({c[key] for c in self.by_vb.get(h, []) + self.by_ib.get(h, [])
                      if game in (None, c["game"])}):
                votes[v] += 1
        return votes


def _strip(name):
    name = re.sub(r"(?i)^(textureoverride|resource)[_ ]*", "", name)
    return _SUFFIX.sub("", name) or name


def _hash(sec):
    return (sec.get("hash") or "").split(";")[0].strip().lower()


def _tex_type(name):
    low = name.lower().replace("metalmap", "materialmap")
    return next((t for t in TEX_TYPES if t.lower() in low), None)


class Analyzer:
    def __init__(self, ini_path, all_variants=True, layout_override="", game="", db=None):
        self.ini = I.IniFile(ini_path)
        self.all = all_variants
        self.override = " ".join(layout_override.upper().split())
        if self.override and any(t not in B.UV_TOKENS for t in self.override.split()):
            raise ValueError("UV layout override may only use C4, C16, T4 and T8")
        self.db = db or HashDB.shared()
        self.cache = {}
        self.layouts = {}
        self.overrides = [s for s in self.ini.sections if I.is_override(s)]
        hashes = dict.fromkeys(_hash(s) for s in self.overrides)  # in the order of the ini
        self.res = Result("")
        self.game = GAMES[game] if game else self._detect(hashes)
        self.votes = self.db.vote(hashes, game=self.game.key)
        self.res.game = self.game
        self.res.children = list(self.ini.children.values())
        # many weapons share their hashes: believe the names in the mod
        said = re.sub(r"[^a-z0-9]", "", " ".join(
            [self.ini.path.parent.name, self.ini.path.stem, *(s.name for s in self.overrides)]).lower())
        for char in self.votes:
            if char.lower() in said:
                self.votes[char] += 0.5 + len(char) / 1000
        self.res.character = self.votes.most_common(1)[0][0] if self.votes else (
            self.ini.path.parent.name if self.ini.path.stem.lower() in ("mod", "merged") else self.ini.path.stem)

    def _detect(self, hashes):
        votes = self.db.vote(hashes, "game")
        if votes:
            return GAMES[votes.most_common(1)[0][0]]
        for marker, _ in self.ini.markers.most_common():
            return next(g for g in GAMES.values() if g.marker == marker)
        # unknown hashes, nothing written down: the bone buffer's slot tells games apart
        slots = {k for s in self.overrides for _, k, v, _ in I.walk(s.body) if "blend" in v.lower()}
        guess = "zzz" if "vb2" in slots else "gi"
        if any(re.match(r"(?i)(pre )?(ib|vb\d)$", k) for s in self.overrides for _, k, _, _ in I.walk(s.body)):
            also = " (Honkai Impact 3rd works the same)" if guess == "gi" else ""
            self.warn(f"Unknown game, assumed {GAMES[guess].label}{also}. "
                      "If it looks wrong, choose the game in the import options")
        return GAMES[guess]

    def _pick(self, table, h):
        cands = [c for c in table.get(h, []) if c["game"] == self.game.key]
        return max(cands, key=lambda c: self.votes[c["char"]], default=None)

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
            if self.game.family != "xxmi":
                variables = I.run_present(self.ini, variables)
            groups, draws = self._execute(variables)
            variant = "" if n == 0 else ", ".join(
                f"{k.rsplit(chr(92), 1)[-1]}={v:g}" for k, v in combo.items() if v != defaults[k])
            if self.ini.children:  # merged mod: the folder names say more than numbers
                names = {self.ini.children[d.section.ns].parent.name for d in draws
                         if d.section.ns in self.ini.children}
                if len(names) == 1:
                    variant = names.pop() if variant else ""
            for d in draws:
                self._mesh(d, groups, n == 0, variant, seen)
        self._placeholders()
        self._diagnose()
        self.res.meshes.sort(key=lambda m: (not m.active, bool(m.variant)))
        return self.res

    def _execute(self, variables):
        groups, draws = {}, []
        self.variables, self._ht = variables, None
        for sec in self.overrides:
            if self.game.family == "efmi" and re.search(r"(?i)_lod\d+$", sec.name):
                continue  # the same model again, for when it is far away
            vbs, sec_draws, last = [], [], None
            for draw_type in (1.0, 2.0, 4.0):  # 1 = skinning pass, 2/4 = visible draw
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
                comp = self._pick(self.db.by_vb, _hash(sec))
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
                                     and B.looks_like_position(raw, self.game.vertex)):
                role = "position" if raw.shape[1] >= 24 else None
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
            # in a pack several outfits replace the same part: use the buffers from the same ini
            roles = self._roles(sorted(g.vbs, key=lambda v: v.ns != draw.ib.ns))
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
        if self.game.family != "xxmi":
            m = re.search(r"(?i)component[ _]?(\d+)", draw.section.name) or \
                re.search(r"(?i)component[ _]?(\d+)", draw.label)
            name = f"Component {m.group(1)}" if m else _strip(draw.section.name)
            return self._pick(self.db.by_vb, _hash(draw.section)), name, name
        h = _hash(draw.section)
        comp = self._pick(self.db.by_ib, h)
        base = _strip(draw.section.name)
        if comp:
            first = draw.section.get("match_first_index")
            first = int(first) if first and first.strip().isdigit() else None
            parts = comp["parts"]
            cls = next((c for c, f in parts if f == first), None)
            if cls is None:
                # index offsets shift between game versions: go by letter, then order
                cls = next((c for c, _ in parts if c and base.lower().endswith(c.lower())), parts[0][0])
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
        read = {"xxmi": self._read_xxmi, "wwmi": self._read_wwmi, "efmi": self._read_efmi}[self.game.family]
        source = read(draw, groups, comp, comp_name, part, int(faces.max()))
        if source is None:
            self.warn(f"[{draw.section.name}] has an index buffer but no position buffer")
            return
        n, buffers, decode = source
        key = (path, draw.start, draw.count, draw.base, buffers)
        active = default and draw.active
        if key in seen:
            seen[key].active |= active
            return
        bad = ((faces >= n) | (faces < 0)).any(axis=1)
        if bad.any():
            self.warn(f"{part}: dropped {int(bad.sum())} triangles that point past the vertex buffer")
            faces = faces[~bad]
            if not len(faces):
                return
        used, inv = np.unique(faces, return_inverse=True)
        faces = inv.reshape(-1, 3)
        label = re.sub(r"\s*\(\d+\)\s*$", "", draw.label).strip()
        if self.game.family != "xxmi":  # other comments here are explanations, not names
            named = re.match(r'(?i)draw (?:object )?"?(.+?)"?:?$', label)
            label = named.group(1) if named and not re.match(r"(?i)draw single", label) else ""
        try:
            decoded = {"layout": [], "stride": 0, **decode(used, faces)}
        except ValueError as e:
            self.warn(str(e))
            return
        m = MeshData(part=part, component=comp_name, label=label, condition=draw.condition, variant=variant,
                     active=active, faces=faces, textures=self._textures(draw, part), from_db=comp is not None,
                     **decoded)
        self.res.hashes.add(_hash(draw.section))
        seen[key] = m
        self.res.meshes.append(m)

    @staticmethod
    def _semantics(tokens, blend=()):
        """The vertex description XXMI Tools keeps on each object."""
        out, count, off = [], Counter(), 0
        fields = [B.TOKENS[t][0::3] + (B.SIZE[t],) for t in tokens]
        at = next((i for i, f in enumerate(fields) if f[0] in ("COLOR", "TEXCOORD")), len(fields))
        if fields and blend:
            fields[at:at] = blend
        for sem, fmt, size in fields:
            out.append({"SemanticName": sem, "SemanticIndex": count[sem], "Format": fmt, "InputSlot": 0,
                        "AlignedByteOffset": off, "InputSlotClass": "per-vertex",
                        "InstanceDataStepRate": 0})
            count[sem] += 1
            off += size
        return {"layout": out, "stride": off}

    @staticmethod
    def _bones(w, i, used):
        live = i[w > 0]
        return {"weights": w[used], "indices": i[used], "group_count": int(live.max()) + 1 if live.size else 0}

    def _read_xxmi(self, draw, groups, comp, comp_name, part, max_index):
        group, roles = self._find_group(draw, groups, comp, max_index)
        if "position" not in roles:
            return None
        key = tuple(sorted((r, v[0].ns, v[0].name.lower()) for r, v in roles.items()))

        def decode(used, faces):
            info = comp or (group.comp if group else None) or {}
            pos_raw = roles["position"][1]
            out, sems = {"weights": None, "indices": None, "group_count": 0}, ()
            if "blend" in roles:
                decoded = B.decode_blend(roles["blend"][1])
                if decoded:
                    out = self._bones(*decoded[:2], used)
                    sems = decoded[2]
                else:
                    self.warn(f"{comp_name}: blend buffer has an unknown format, no weights imported")
            if "blend" in roles or "texcoord" in roles:
                head = "P12 N12 G16"
                if pos_raw.shape[1] == 44:
                    head += " C4"  # HI3 part 2 keeps the colour here
                known = info.get("layout")
            else:  # everything may be in one buffer (weapons)
                head = self._layout(comp_name, roles["position"][0], pos_raw, used, faces, info.get("static"), self.game.vertex)
                known = None
            tokens = (head or "P12 N12 G16").split()
            size = sum(B.SIZE[t] for t in tokens)
            if pos_raw.shape[1] < size:
                raise ValueError(f"{comp_name}: unknown position buffer format (stride {pos_raw.shape[1]})")
            fields = B.decode_fields(pos_raw[used], " ".join(tokens))
            tex_raw = roles["texcoord"][1] if "texcoord" in roles else (
                pos_raw[:, size:] if pos_raw.shape[1] > size else None)
            if tex_raw is not None:
                chosen = self._layout(comp_name, roles.get("texcoord", roles["position"])[0], tex_raw, used, faces, known, self.game.texcoord)
                if chosen:
                    fields += B.decode_fields(tex_raw[used], chosen)
                    tokens += chosen.split()
            elif not any(t.startswith("T") for t in tokens):
                self.warn(f"{comp_name}: no texcoord buffer, so no UVs")
            nrm = next((a[:, :3] for name, _, a in fields if name == "NORMAL"), None)
            if nrm is not None and "N4U" in tokens:
                nrm = nrm * 2 - 1
            return {**out, "positions": fields[0][2][:, :3], "normals": nrm,
                    "texcoord": [f for f in fields if f[0].startswith(("COLOR", "TEXCOORD"))],
                    **self._semantics(tokens, sems)}

        return min(len(v[1]) for v in roles.values()), key, decode

    # ------------------------------------------- Wuthering Waves and Endfield

    def _slot(self, draw, slot, *names):
        """The buffer bound to a slot, or by name when a shader fills the slot."""
        res = draw.vbs.get(slot)
        if res is None or self._load(res) is None:
            res = next((x for x in (self.ini.find(n, draw.ib.ns) for n in names) if x), None)
        raw = self._load(res) if res else None
        return res, raw

    def _file(self, name, ns, dtype):
        res = self.ini.find(name, ns)
        try:
            path = self.ini.resource_path(res) if res else None
        except ValueError:
            return None
        if path is None or not path.is_file():
            return None
        if path not in self.cache:
            data = np.fromfile(path, np.uint8)
            self.cache[path] = data[:len(data) // np.dtype(dtype).itemsize * np.dtype(dtype).itemsize].view(dtype)
        return self.cache[path]

    def _read_wwmi(self, draw, groups, comp, comp_name, part, max_index):
        slots = {k: self._slot(draw, f"vb{i}", f"Resource{k}Buffer")
                 for i, k in enumerate(("Position", "Vector", "Texcoord", "Color", "Blend"))}
        slots = {k: v for k, v in slots.items() if v[1] is not None}
        if "Position" not in slots or slots["Position"][1].shape[1] != 12:
            # not made with WWMI Tools
            return self._read_xxmi(draw, groups, comp, comp_name, part, max_index)
        n = min(len(raw) for _, raw in slots.values())
        key = tuple((k, r.ns, r.name.lower()) for k, (r, _) in slots.items())
        ns = draw.ib.ns

        def decode(used, faces):
            raw = {k: v[used] for k, (_, v) in slots.items()}
            pos = B.decode_fields(raw["Position"], "P12")[0][2]
            out = {"positions": pos, "normals": None, "texcoord": [],
                   "weights": None, "indices": None, "group_count": 0}
            if "Vector" in raw and raw["Vector"].shape[1] >= 8:
                out["normals"] = B.decode_fields(raw["Vector"], "G4 N4")[1][2][:, :3]
            if "Color" in raw and raw["Color"].shape[1] == 4:
                out["texcoord"] += B.decode_fields(raw["Color"], "C4")
            if "Texcoord" in raw:
                got = B.decode_fields(raw["Texcoord"], " ".join(B.WW_TEXCOORD[:raw["Texcoord"].shape[1] // 4]))
                out["texcoord"] += [("COLOR1" if name == "COLOR" else name, t, a) for name, t, a in got]
            else:
                self.warn(f"{comp_name}: no texcoord buffer, so no UVs")
            if "Blend" in slots:
                w, i = B.ww_blend(slots["Blend"][1], self._file("ResourceBlendRemapVertexVGBuffer", ns, "<u2"))
                out.update(self._bones(w, i, used))
            keys = [self._file(f"ResourceShapeKey{x}Buffer", ns, t)
                    for x, t in (("Offset", "<u4"), ("VertexId", "<u4"), ("VertexOffset", "<f2"))]
            if all(k is not None and len(k) for k in keys):
                back = np.full(n, -1)
                back[used] = np.arange(len(used))
                out["shapekeys"] = {}
                for k, (ids, delta) in B.ww_shapekeys(*keys, n).items():
                    at = back[ids]
                    if (at >= 0).any():
                        out["shapekeys"][k] = at[at >= 0], delta[at >= 0]
            return out

        return n, key, decode

    def _read_efmi(self, draw, groups, comp, comp_name, part, max_index):
        number = comp_name.rsplit(" ", 1)[-1]
        slots = [self._slot(draw, f"vb{i}", f"Resource_Component{number}_VB{i}") for i in range(3)]
        if slots[0][1] is None or slots[0][1].shape[1] < 12:
            return None
        n = min(len(raw) for _, raw in slots if raw is not None)
        key = tuple((r.ns, r.name.lower()) for r, raw in slots if raw is not None)

        def decode(used, faces):
            vb0, vb1, vb2 = (raw for _, raw in slots)
            stride = vb0.shape[1]
            out = {"normals": None, "texcoord": [], "weights": None, "indices": None, "group_count": 0}
            packed = B.ef_packed_normal(vb0[used, 12:16]) if stride >= 16 else None
            if packed is not None:
                out["normals"] = packed
                fields = B.decode_fields(vb0[used], "P12")
            else:
                head = B.guess_layout(vb0[used], B.EF_VB0)[0] if stride in B.EF_VB0 else "P12"
                fields = B.decode_fields(vb0[used], head)
                out["normals"] = next((a[:, :3] for name, _, a in fields if name == "NORMAL"), None)
            out["positions"] = fields[0][2]
            if out["normals"] is None and vb0[used, 12:].any():
                self.warn(f"{comp_name}: unknown normal format, Blender will calculate the shading")
            if vb1 is not None:
                chosen = self._layout(comp_name, slots[1][0], vb1, used, faces, None, B.EF_VB1)
                if chosen:
                    out["texcoord"] = B.decode_fields(vb1[used], chosen)
            if vb2 is not None:
                bones = B.ef_blend(vb2, slots[2][0].get("format"))
                if bones:
                    out.update(self._bones(*bones, used))
                else:
                    self.warn(f"{comp_name}: bone buffer has an unknown format, no weights imported")
            return out

        return n, key, decode

    def _layout(self, name, res, raw, used, faces, known, table):
        key = (res.ns, res.name.lower(), raw.shape[1], id(table))
        if key not in self.layouts:
            if self.override and B.layout_size(self.override) == raw.shape[1]:
                got = self.override, "manual override"
            else:
                got = B.guess_layout(raw[used], table, faces[:: max(1, len(faces) // 5000)], known)
            self.layouts[key] = got[0]
            self.res.notes.append(f"{name}: stride {raw.shape[1]} -> {got[0]} ({got[1]})")
            if got[0] is None:
                self.warn(f"{name}: cannot decode a vertex stride of {raw.shape[1]}")
        return self.layouts[key]

    # ------------------------------------------------------------- textures

    def _textures(self, draw, part):
        if self.game.family != "xxmi":
            return self._bound_textures(draw) or self._shared_textures(part)
        out = {}
        slots = _SLOTS if self.game.key == "zzz" else {}
        for slot, res in draw.textures.items():
            kind = _tex_type(slot) or _tex_type(res.name) or slots.get(slot)
            if kind:
                out.setdefault(kind, res)
        for kind, res in self._hash_textures().get(part, {}).items():
            out.setdefault(kind, res)
        names = [part.lower(), _strip(draw.section.name).lower()]
        # in a merged mod every outfit has a texture with the same name
        own = {draw.section.ns, draw.ib.ns, self.ini.main_ns}
        for (ns, name), res in self.ini.lookup.items():
            kind = _tex_type(name)
            if kind and ns in own and name.startswith("resource") and kind not in out and \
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

    def _bound_textures(self, draw):
        """EFMI Tools binds textures right before drawing. The base colour is the largest sRGB one.
        RabbitFX, a helper for Wuthering Waves, says what each texture is."""
        best, named = None, {}
        for slot, res in draw.textures.items():
            try:
                p = self.ini.resource_path(res) if _tex_type(slot) else None
            except ValueError as e:
                self.warn(str(e))
                continue
            if p and p.is_file():
                named[_tex_type(slot)] = p
        if named:
            return named
        for slot, res in draw.textures.items():
            try:
                p = self.ini.resource_path(res) if slot.startswith("ps-t") else None
            except ValueError as e:
                self.warn(str(e))
                continue
            if p and p.is_file():
                w, h, srgb = dds_info(p)
                if srgb and (best is None or w * h > best[0]):
                    best = w * h, p
        return {"Diffuse": best[1]} if best else {}

    def _shared_textures(self, part):
        """WWMI/EFMI Tools name textures after the components that use them
        ("Components-0-3 t=fde0f298.dds", "c=3-14 f=BC7_UNORM_SRGB t=50998311.dds"), not after what they show. The base
        colour is stored as sRGB, in the largest image used by the fewest parts."""
        if not hasattr(self, "_st"):
            self._st = []
            for (_, name), res in self.ini.lookup.items():
                if not name.startswith("resource") or not res.get("filename"):
                    continue
                try:
                    p = self.ini.resource_path(res)
                except ValueError as e:
                    self.warn(str(e))
                    continue
                m = re.match(r"(?i)(?:components?-|c=)([\d-]+)", p.name)
                if m and p.is_file():
                    w, h, srgb = dds_info(p)
                    if srgb:
                        users = {int(x) for x in m.group(1).split("-") if x}
                        self._st.append(((len(users), -w * h, p.name), users, p))
        number = part.rsplit(" ", 1)[-1]
        hits = [(rank, p) for rank, users, p in self._st if number.isdigit() and int(number) in users]
        return {"Diffuse": min(hits)[1]} if hits else {}

    def _hash_textures(self):
        """Mods that replace textures by texture hash: `this = ResourceX`."""
        if self._ht is None:
            self._ht = {}
            for sec in self.overrides:
                hit = self.db.textures.get(f"{self.game.key}:{_hash(sec)}")
                if not hit:
                    continue
                m = I.Machine(self.ini, self.variables, False)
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
            if c["game"] != self.game.key or self.game.family != "xxmi":
                continue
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


def dds_info(path):
    """(width, height, is_srgb)"""
    with open(path, "rb") as f:
        head = f.read(148)
    if len(head) < 148 or head[:4] != b"DDS ":
        return 0, 0, path.suffix.lower() in (".png", ".jpg", ".jpeg")
    h, w = np.frombuffer(head, "<u4", 2, 12)
    fmt = int(np.frombuffer(head, "<u4", 1, 128)[0]) if head[84:88] == b"DX10" else 0
    return int(w), int(h), fmt in (29, 72, 75, 78, 91, 93, 99)


def analyze(ini_path, all_variants=True, layout_override="", game="", db=None):
    from . import eff  # needs the classes above
    if eff.is_eff(ini_path):
        return eff.analyze(ini_path, all_variants)
    return Analyzer(ini_path, all_variants, layout_override, game, db).run()
