# SPDX-License-Identifier: GPL-3.0-or-later
"""Reads Arknights: Endfield mods made for the EFF loader (mod.ini + .effres files).

EFF replaces the game's own model files instead of graphics buffers, so these mods
say much more than 3DMigoto ones: every bone has its real name, and the skeleton
comes along. An .effres file is a 72 byte header, some metadata, the data the game
loads and, at the end, the author's editable copy. Only that copy is read here.
"""
import re
import struct
import zlib
from dataclasses import replace
from pathlib import Path

import numpy as np

from .analyze import MeshData, Result
from .games import GAMES
from .ini import evaluate

GAME = replace(GAMES["ef"], family="eff")
MAX_BYTES = 512 * 1024 * 1024
MESH, SKELETON = 1, 8
_HEADER = struct.Struct("<16sIIQQ32s")
_BASE = ("_BaseMap", "_BaseColorMap", "_MainTex", "_AlbedoMap", "_BaseTex")
_KIND = {"_BumpMap": "NormalMap", "_NormalMap": "NormalMap", "_EmissionMap": "GlowMap",
         "_MetallicGlossMap": "MaterialMap"}
# Meshes are stored Z-up, bone transforms Y-up; both left-handed
_TO_MESH = np.array(((1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0), (0, 0, 0, 1)), float)


def is_eff(path):
    """Whether an ini belongs to EFF: it has a [Mod] section with a format."""
    try:
        with open(path, "rb") as f:
            text = f.read(1 << 20).decode("utf-8-sig", "replace")
    except OSError:
        return False
    return bool(re.search(r"(?ms)^\[Mod\]\s*$[^\[]*?^format\s*=", text)) or bool(
        re.search(r"(?mi)^path\s*=.*\.effres\s*$", text))


def read_ini(path):
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError(f"{path.name} is too large to be a mod ini")
    sections, current, key = {}, None, None
    for line in path.read_text("utf-8-sig", "replace").splitlines():
        text = line.strip()
        if not text or text[0] in ";#":
            continue
        head = re.match(r"\[([^\]]+)\]\s*$", line)
        if head:
            current, key = sections.setdefault(head[1].strip(), {}), None
        elif current is None:
            continue
        elif line[0] in " \t" and key:
            current[key] += "\n" + text
        elif "=" in text:
            key, value = (x.strip() for x in text.split("=", 1))
            current[key] = value
    return sections


# ---------------------------------------------------------------------- files

class _Reader:
    def __init__(self, data, name):
        self.data, self.pos, self.name = data, 0, name

    def take(self, size):
        end = self.pos + size
        if size < 0 or end > len(self.data):
            raise ValueError(f"{self.name} is damaged")
        self.pos = end
        return self.data[end - size:end]

    def int(self):
        return struct.unpack("<i", self.take(4))[0]

    def array(self, dtype="<f4", width=1):
        count = self.int()
        return np.frombuffer(self.take(count * np.dtype(dtype).itemsize * width), dtype)

    def _text(self, raw):
        return raw.decode("utf-8", "replace")

    def string(self):
        size = shift = 0
        while True:
            byte = self.take(1)[0]
            size |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return self._text(self.take(size))
            if shift > 28:
                raise ValueError(f"{self.name} is damaged")

    def string16(self):
        return self._text(self.take(struct.unpack("<H", self.take(2))[0]))

    def many(self, read):
        count = self.int()
        if not 0 <= count <= len(self.data):
            raise ValueError(f"{self.name} is damaged")
        return [read() for _ in range(count)]


def read_effres(path, kind, magic):
    """The author's copy inside an .effres file."""
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path.name} is too large")
    data = path.read_bytes()
    if len(data) < _HEADER.size or not data.startswith(b"EFF_AUTHOR_FILE"):
        raise ValueError(f"{path.name} is not a file EFF 2 made (too old, or damaged)")
    name, version, found, meta, size, _ = _HEADER.unpack_from(data)
    if version != 3 or found != kind or _HEADER.size + meta + size != len(data):
        raise ValueError(f"{path.name} is damaged, or from an EFF version this add-on does not know")
    author = data[_HEADER.size + meta:]
    if kind == MESH:
        # the metadata ends with: game size, author size, and a 64 letter hash
        if meta < 88:
            raise ValueError(f"{path.name} is damaged")
        game, own = struct.unpack_from("<QQ", data, _HEADER.size + meta - 88)
        if game + own != size:
            raise ValueError(f"{path.name} is damaged")
        author = author[game:]
    if not author.startswith(magic):
        raise ValueError(f"{path.name} has no editable model inside")
    return author


def read_mesh(path):
    data = read_effres(path, MESH, b"EFFMESH\0")
    r = _Reader(data, path.name)
    r.take(8)
    version = r.int()
    if version == 7:  # version 6, compressed
        size = r.int()
        if not 12 <= size <= MAX_BYTES:
            raise ValueError(f"{path.name} is damaged")
        try:
            data = zlib.decompressobj().decompress(data[16:], size)
        except zlib.error:
            data = b""
        if len(data) != size:
            raise ValueError(f"{path.name} is damaged")
        r = _Reader(data, path.name)
        r.take(8)
        version = r.int()
    if version != 6:
        raise ValueError(f"{path.name}: EFF mesh version {version} is not supported")
    r.string(), r.string(), r.string()  # axes, original asset, name
    n = r.int()
    if n < 0:
        raise ValueError(f"{path.name} is damaged")

    def per_vertex(values, least=1):
        width = len(values) // n if n else 0
        return values.reshape(n, width) if width >= least and width * n == len(values) else None

    out = {"positions": per_vertex(r.array(), 3), "normals": per_vertex(r.array(), 3)}
    r.array()  # tangents: Blender derives them
    out["color"] = per_vertex(r.array(), 3)
    out["uvs"] = [per_vertex(r.array(), 2) for _ in range(8)]
    indices = r.array("<u4").astype(np.int64)
    r.array("<u4", 6)  # submeshes: always one per part
    skin = r.array("<u4", 8).reshape(-1, 8)
    out["binds"] = r.array("<f4", 16).reshape(-1, 4, 4).astype(float)
    r.array("<u4")  # name hashes
    out["bones"] = r.many(r.string)
    r.many(r.string)
    r.many(lambda: (r.string(), r.string(), r.take(4)))
    for _ in range(r.int()):  # where each bone could come from
        r.many(lambda: (r.string(), r.string(), r.take(4)))
    moves = r.array(np.dtype([("v", "<u4"), ("d", "<f4", 9)]))
    frames = r.many(lambda: (r.string(), *struct.unpack("<II3B", r.take(11))))
    channels = r.many(lambda: (r.string(), *struct.unpack("<III", r.take(12))))

    if out["positions"] is None or len(indices) % 3:
        raise ValueError(f"{path.name} is damaged")
    out["faces"] = indices.reshape(-1, 3)
    if len(out["faces"]) and indices.max() >= n:
        raise ValueError(f"{path.name} is damaged")
    if len(skin) and len(skin) == n and len(out["bones"]) == len(out["binds"]):
        weights, bones = skin[:, :4].copy().view("<f4"), skin[:, 4:].astype(np.int64)
        if (bones[weights > 0] >= len(out["bones"])).any():
            raise ValueError(f"{path.name} is damaged")
        out["skin"] = np.nan_to_num(weights), bones
    else:
        out["skin"] = None
    out["shapes"] = {}
    for name, _, first, count in channels:
        if not count or first + count > len(frames):
            continue
        # in-between frames are rare; the last one is the full shape
        _, start, size, *_ = frames[first + count - 1]
        part = moves[start:start + size]
        part = part[part["v"] < n]
        out["shapes"][name] = part["v"].astype(np.int64), part["d"][:, :3]
    return out


def read_skeleton(path):
    """{bone path: position in the space of the meshes}, parents first"""
    r = _Reader(read_effres(path, SKELETON, b"EFFSKA1\0"), path.name)
    r.take(8)
    version, count = r.int(), r.int()
    if version not in (1, 2) or not 0 < count <= 16384:
        raise ValueError(f"{path.name}: EFF skeleton version {version} is not supported")
    r.string16()
    world, bones = [], {}
    for number in range(count):
        name = r.string16()
        parent, *v = struct.unpack("<i10f", r.take(44))
        if version == 2:
            r.take(1)
        m = np.eye(4)
        x, y, z, w = v[3:7]
        m[:3, :3] = np.array(((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
                              (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
                              (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))) * v[7:]
        m[:3, 3] = v[:3]
        if 0 <= parent < number:
            m = world[parent] @ m
        world.append(m)
        if name:
            bones[name] = (_TO_MESH @ m)[:3, 3]
    return bones


# -------------------------------------------------------------------- package

def _variables(ini):
    """Default value of every control. EFF variables are case-sensitive in theory,
    never in practice."""
    values, derived = {"true": 1.0, "false": 0.0}, {}
    for name, sec in ini.items():
        if name == "Constants":
            for key, value in sec.items():
                values[key.split()[-1].lower()] = evaluate(value, values)
        elif name.startswith("Parameter") and "variable" in sec:
            var = sec["variable"].lower()
            if "value" in sec:
                derived[var] = sec["value"]
            else:
                values[var] = evaluate(sec.get("default", "0"), {"true": 1.0, "false": 0.0})
    for _ in derived:  # they may use each other
        values.update({k: evaluate(v, values) for k, v in derived.items()})
    return values


def _labels(ini):
    """What the author called each control."""
    out = {}
    for name, sec in ini.items():
        if name.startswith(("Key", "Parameter", "UI")) and sec.get("label"):
            for var in [k for k in sec if k.startswith("$")] + [sec.get("variable", "")]:
                if var:
                    out.setdefault(var.lower(), sec["label"])
    return out


def _condition(expr, labels):
    expr = re.sub(r"\$\w+", lambda m: labels.get(m[0].lower(), m[0]), " ".join(expr.split()))
    if not re.search(r"&&|!(?!=)", expr) or "||" not in expr and not re.search(r"!(?!=)", expr):
        expr = re.sub(r"[()]", "", expr)  # EFF writes ((a == 0) || (a == 1))
    return expr


def _visible(ini):
    """{part: condition}, from the part itself and from rules that always apply"""
    out = {name: sec.get("visible", "1") for name, sec in ini.items() if name.startswith("Part")}
    for name, sec in ini.items():
        target = sec.get("target", "")
        rule = re.fullmatch(r"target\.visible\s*=\s*([^\n]+)", sec.get("do", "").strip())
        if name.startswith("Rule") and "on" not in sec and target in out and rule:
            when = sec.get("when")
            expr = rule[1] if not when else f"(!({when}) || ({rule[1]}))"
            out[target] = expr if out[target] == "1" else f"({out[target]}) && ({expr})"
    return out


class _Package:
    def __init__(self, path):
        self.root = Path(path).resolve().parent
        self.ini = read_ini(Path(path))
        self.warnings = []

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def file(self, relative):
        """A file of the mod; never outside its folder."""
        p = self.root
        for part in relative.strip('"').replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part != ".." and not (p / part).exists() and p.is_dir():
                part = next((c.name for c in p.iterdir() if c.name.lower() == part.lower()), part)
            p = p / part
        p = p.resolve()
        if not p.is_relative_to(self.root):
            raise ValueError(f"This mod points outside its own folder: {relative}")
        if not p.is_file():
            raise ValueError(f"Missing file: {p.name}")
        return p

    def textures(self, material):
        out = {}
        used = {k[8:]: v for k, v in self.ini.get(material, {}).items() if k.startswith("texture.")}
        base = next((k for k in _BASE if k in used), None)
        for prop, section in used.items():
            sec = self.ini.get(section, {})
            relative = sec.get("dds") or sec.get("path")
            if not relative:
                continue  # a texture of the game
            try:
                p = self.file(relative)
            except ValueError as e:
                self.warn(str(e))
                continue
            out["Diffuse" if prop == base else _KIND.get(prop, prop.strip("_"))] = p
        return out


def _name(section):
    """'Partbody_01_0.stoc_94280a60c6' -> 'body_01_0.stoc'"""
    name = re.sub(r"_[0-9a-f]{8,}(?=$|_mat\d+$)", "", section[4:])
    return name or section


def analyze(ini_path, all_variants=True):
    pack = _Package(ini_path)
    ini = pack.ini
    mod = ini.get("Mod", {})
    res = Result(mod.get("id") or pack.root.name, game=GAME, warnings=pack.warnings)
    if mod.get("format") != "3":
        pack.warn("This mod was made for an old EFF version. Its author has to export it again")
        return res
    variables, labels, visible = _variables(ini), _labels(ini), _visible(ini)
    shown = set()
    for name, sec in ini.items():
        if name.startswith("Replace"):
            shown |= {p.strip() for p in sec.get("parts", "").split(",")}
            res.hashes.add(sec.get("target.path", name).lower() + "|" + sec.get("target.asset", ""))
    names, meshes, bones = set(), {}, {}
    for section, sec in ini.items():
        if not section.startswith("Part") or "mesh" not in sec:
            continue
        seen = evaluate(visible[section], variables) != 0
        # shadow-only parts, and parts that nothing uses, never show up in the game
        seen &= sec.get("material_scope") != "shadows"
        seen &= section in shown or sec.get("additive") in ("1", "true") or not shown
        if not (seen or all_variants):
            continue
        source = ini.get(sec["mesh"], {})
        try:
            path = pack.file(source.get("path", sec["mesh"]))
            if path not in meshes:
                meshes[path] = read_mesh(path)
        except ValueError as e:
            pack.warn(str(e))
            continue
        data = meshes[path]
        if not len(data["faces"]):
            continue
        name, n = _name(section), 2
        while name in names:
            name, n = f"{_name(section)} {n}", n + 1
        names.add(name)
        rig = source.get("skeleton", "")
        if data["skin"] and rig not in bones:
            bones[rig] = {}
            if "Skeleton" + rig in ini:
                try:
                    bones[rig] = read_skeleton(pack.file(ini["Skeleton" + rig].get("path", "")))
                except ValueError as e:
                    pack.warn(str(e))
        condition = visible[section]
        res.meshes.append(_mesh(name, data, pack.textures(sec.get("material", "")), seen,
                                "" if condition in ("1", "true") else _condition(condition, labels)))
        m = res.meshes[-1]
        if data["skin"]:
            m.rig = rig
            for bone, bind in zip(data["bones"], data["binds"]):
                if bone not in bones[rig]:  # not in the skeleton: where the mesh expects it
                    try:
                        bones[rig][bone] = np.linalg.inv(bind if abs(bind[3, :3]).max() < 1e-4 else bind.T)[:3, 3]
                    except np.linalg.LinAlgError:
                        bones[rig][bone] = np.zeros(3)
        for shape in m.shapekeys:
            value = evaluate(sec.get("shape." + shape, "0"), variables)
            m.shape_values[shape] = min(max(value or 0.0, 0.0), 1.0)
    res.rigs = {rig or "Skeleton": _hierarchy(b) for rig, b in bones.items() if b}
    for m in res.meshes:
        if m.bone_names is not None:
            m.rig = m.rig or "Skeleton"
            m.bone_names = [res.rigs[m.rig][b][0] for b in m.bone_names]
    res.meshes.sort(key=lambda m: not m.active)
    if not res.meshes and not pack.warnings:
        pack.warn("This EFF mod contains no 3D model, only effects, textures or animations")
    return res


def _mesh(name, data, textures, active, condition):
    used, faces = np.unique(data["faces"], return_inverse=True)
    texcoord = []
    if data["color"] is not None:
        texcoord.append(("COLOR", "", data["color"][used]))
    for number, uv in enumerate(data["uvs"]):
        if uv is not None:
            texcoord.append((f"TEXCOORD{number or ''}", "", uv[used]))
    back = np.full(len(data["positions"]), -1)
    back[used] = np.arange(len(used))
    shapes = {}
    for key, (verts, move) in data["shapes"].items():
        ok = back[verts] >= 0
        shapes[key] = back[verts][ok], move[ok]
    weights, bones = data["skin"] or (None, None)
    return MeshData(
        part=name, component=name, label=name, condition=condition, variant="", active=active,
        positions=data["positions"][used, :3], faces=faces.reshape(-1, 3),
        normals=None if data["normals"] is None else data["normals"][used, :3],
        weights=None if weights is None else weights[used], indices=None if bones is None else bones[used],
        group_count=len(data["bones"]), texcoord=texcoord, layout=[], stride=0, textures=textures,
        from_db=False, shapekeys=shapes, bone_names=data["bones"] if weights is not None else None)


def _hierarchy(bones):
    """{path: (short unique name, parent path, position)}, parents first"""
    out, names = {}, set()
    for path in sorted(bones, key=lambda p: p.count("/")):
        parent = path.rpartition("/")[0]
        while parent and parent not in bones:
            parent = parent.rpartition("/")[0]
        # Blender allows 63 bytes
        short = path.rpartition("/")[2].encode()[:58].decode(errors="ignore") or "bone"
        name, n = short, 1
        while name in names:
            name, n = f"{short}.{n:03}", n + 1
        names.add(name)
        out[path] = name, parent, np.nan_to_num(bones[path])
    return out
