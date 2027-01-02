# SPDX-License-Identifier: GPL-3.0-or-later
"""python -m unittest discover tests     (Blender tests run if bpy is importable)"""
import base64
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
from migoto_mod_importer import buffers as B, ini as I  # noqa: E402
from migoto_mod_importer import archive as Z  # noqa: E402
from migoto_mod_importer.analyze import analyze  # noqa: E402

try:
    import bpy
except ImportError:
    bpy = None

# real hashes: Anby's body
BLEND, IB, TEX_DIFFUSE = "137cbdbe", "4816de84", "215ff74d"


def grid(n=12, offset=0.0):
    """Synthetic wavy sheet with unit normals, smooth UVs and two bones."""
    u, v = [a.ravel().astype("f4") for a in np.meshgrid(np.linspace(0.05, .95, n), np.linspace(0.05, .95, n))]
    pos = np.column_stack([u + offset, v, np.sin(u * 3)]).astype("f4")
    nrm = np.tile(np.array([0, 0, 1], "f4"), (len(u), 1))
    tan = np.tile(np.array([1, 0, 0, 1], "f4"), (len(u), 1))
    q = np.arange(n * (n - 1)).reshape(-1, n)[:, :-1].ravel()
    faces = np.concatenate([np.column_stack([q, q + 1, q + n]), np.column_stack([q + 1, q + n + 1, q + n])])
    return pos, nrm, tan, np.column_stack([u, v]), faces


def write(d, name, offset=0.0, layout="C4 T4 T8 T4", index="<u4"):
    pos, nrm, tan, uv, faces = grid(offset=offset)
    n = len(pos)
    (d / f"{name}Position.buf").write_bytes(np.hstack([pos, nrm, tan]).tobytes())
    w = np.zeros((n, 4), "f4")
    w[:, 0], w[:, 1] = .75, .25
    i = np.tile(np.array([3, 1, 0, 0], "u4"), (n, 1))
    (d / f"{name}Blend.buf").write_bytes(np.hstack([w.view("u1"), i.view("u1")]).tobytes())
    cols, k = [], 0
    for t in layout.split():
        if t == "C4":
            cols.append(np.tile(np.array([128, 64, 0, 255], "u1"), (n, 1)))
        else:
            data = uv if k != 1 else uv * 2 - 1
            cols.append(np.ascontiguousarray(data.astype("<f2" if t == "T4" else "<f4")).view("u1").reshape(n, -1))
            k += 1
    tex = np.hstack(cols)
    (d / f"{name}Texcoord.buf").write_bytes(tex.tobytes())
    (d / f"{name}.ib").write_bytes(faces.astype(index).tobytes())
    return tex.shape[1], faces.size


def resources(name, stride=20, fmt="DXGI_FORMAT_R32_UINT", suffix="", folder=""):
    out = ""
    for role, s in (("Position", 40), ("Blend", 32), ("Texcoord", stride)):
        out += f"[Resource{name}{role}{suffix}]\ntype = Buffer\nstride = {s}\nfilename = {folder}{name}{role}.buf\n"
    return out + f"[Resource{name}IB{suffix}]\ntype = Buffer\nformat = {fmt}\nfilename = {folder}{name}.ib\n"


SIMPLE = """
[TextureOverrideBodyBlend]
hash = {blend}
handling = skip
if DRAW_TYPE == 2 || DRAW_TYPE == 4
  vb1 = ResourceBodyTexcoord
  vb2 = ResourceBodyBlend
elif DRAW_TYPE == 1
  vb0 = ResourceBodyPosition
  vb2 = ResourceBodyBlend
  Draw = 144, 0
endif
[TextureOverrideBodyA]
hash = {ib}
match_first_index = 0
handling = skip
ib = ResourceBodyIB
{draws}
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "mod"
        self.dir.mkdir()
        self.addCleanup(self.tmp.cleanup)

    def ini(self, text, name="mod.ini"):
        p = self.dir / name
        p.write_text(text, "utf-8")
        return p


class Expressions(unittest.TestCase):
    def test_values(self):
        v = {"$\\m\\a": 2.0, "$\\other\\b": 5.0, "draw_type": 1.0}
        for expr, want in [("$a == 2", 1), ("$A==1||$a==2", 1), ("!($a > 1) && 1", 0), ("$\\other\\b - 1 == 4", 1),
                           ("DRAW_TYPE == 2", 0), ("$a % 2 === 0", 1), ("-$a * 3 + 1", -5), ("$a !== 2", 0),
                           ("$nope == 1", None), ("$nope == 1 && 0", 0), ("ps->srv_type(3) > 0", None), ("(", None)]:
            self.assertEqual(I.evaluate(expr, I.scoped(v, "m")), want, expr)


class Mods(Base):
    def test_unknown_hashes_still_work(self):
        stride, n = write(self.dir, "Body")
        r = analyze(self.ini(SIMPLE.format(blend="00000000", ib="00000001", draws=f"drawindexed = {n}, 0, 0")
                             + resources("Body", stride)))
        (m,) = r.meshes
        self.assertEqual((m.part, m.from_db, len(m.faces), m.group_count, m.active), ("BodyA", False, n // 3, 4, True))
        self.assertEqual([t for _, t, _ in m.texcoord], "C4 T4 T8 T4".split())
        self.assertEqual([w[:12] for w in r.warnings], ["Unknown game"])
        self.assertEqual(r.game.key, "zzz")

    def test_known_hash_names_and_removed_part(self):
        stride, n = write(self.dir, "Body")
        r = analyze(self.ini(SIMPLE.format(blend=BLEND, ib=IB, draws=f"drawindexed = {n}, 0, 0") + resources("Body", stride)))
        self.assertEqual((r.character, r.meshes[0].part), ("Anby", "AnbyBodyA"))
        self.assertEqual([p[0] for p in r.placeholders], ["AnbyBodyB"])

    def test_draw_toggles(self):
        stride, n = write(self.dir, "Body")
        h = n // 2 // 3 * 3
        ini = self.ini("[Constants]\nglobal persist $hat = 1\nglobal $active = 0\n[KeyHat]\nkey = h\ntype = cycle\n$hat = 0,1\n"
                       + SIMPLE.format(blend=BLEND, ib=IB, draws=f"""
; Base (100)
drawindexed = {h}, 0, 0
if $active == 1 && $hat == 1
  ; Hat (44)
  drawindexed = {n - h}, {h}, 0
else
  ; Bald cap (44)
  drawindexed = {n - h - 3}, {h}, 0
endif""") + resources("Body", stride))
        got = {m.label: m.active for m in analyze(ini).meshes}
        self.assertEqual(got, {"Base": True, "Hat": True, "Bald cap": False})
        self.assertEqual({m.label for m in analyze(ini, all_variants=False).meshes}, {"Base", "Hat"})

    def test_merged_mod(self):
        """genshin_merge_mods style: whole outfits switched by $swapvar."""
        for k in (0, 1, 2):
            (self.dir / str(k)).mkdir()
            stride, n = write(self.dir / str(k), "Body", offset=k)

        def switch(role, slot, extra=""):
            s = ""
            for k in (0, 1, 2):
                s += f"{'if' if not k else 'else if'} $swapvar == {k}\n  {slot} = ResourceBody{role}.{k}\n{extra}"
            return s + "endif\n"
        res = "".join(resources("Body", stride, suffix=f".{k}", folder=f"{k}\\") for k in (0, 1, 2))
        r = analyze(self.ini(f"""[Constants]
global persist $swapvar = 1
[TextureOverrideBodyBlend]
hash = {BLEND}
run = CommandListBodyBlend
[TextureOverrideBodyTexcoord]
hash = a33e8b5e
run = CommandListBodyTexcoord
[TextureOverrideBodyA]
hash = {IB}
match_first_index = 0
run = CommandListBodyA
[CommandListBodyBlend]
{switch("Position", "vb0")}{switch("Blend", "vb2")}
[CommandListBodyTexcoord]
{switch("Texcoord", "vb1")}
[CommandListBodyA]
{switch("IB", "ib", "  drawindexed = auto" + chr(10))}
{res}"""))
        got = {m.variant: (m.active, round(float(m.positions[:, 0].min()))) for m in r.meshes}
        self.assertEqual(got, {"": (True, 1), "swapvar=0": (False, 0), "swapvar=2": (False, 2)})

    def test_other_layouts(self):
        for layout in ["C4 T8 T4 T4", "C4 T4 T8 T4", "C4 T4 T8 T4 T4", "C4 T8 T8 T8", "C4 T8 T8 T8 T8 T8 T8"]:
            with self.subTest(layout):
                stride, n = write(self.dir, "Body", layout=layout)
                r = analyze(self.ini(SIMPLE.format(blend=BLEND, ib=IB, draws=f"drawindexed = {n}, 0, 0")
                                     + resources("Body", stride)))
                self.assertEqual(" ".join(t for _, t, _ in r.meshes[0].texcoord), layout)
                uv = next(a for name, _, a in r.meshes[0].texcoord if name == "TEXCOORD")
                self.assertAlmostEqual(float(uv.max()), .95, 2)

    def test_r16_indices_and_implicit_draw(self):
        stride, n = write(self.dir, "Body", index="<u2")
        r = analyze(self.ini(SIMPLE.format(blend=BLEND, ib=IB, draws="")
                             + resources("Body", stride, "DXGI_FORMAT_R16_UINT")))
        self.assertEqual(len(r.meshes[0].faces), n // 3)

    def test_textures(self):
        stride, n = write(self.dir, "Body")
        for f in ("a.dds", "b.dds"):
            (self.dir / f).write_bytes(b"x")
        r = analyze(self.ini(SIMPLE.format(
            blend=BLEND, ib=IB, draws=f"Resource\\ZZMI\\NormalMap = ref ResourceX\ndrawindexed = {n}, 0, 0")
            + resources("Body", stride) + f"""[TextureOverrideTex]
hash = {TEX_DIFFUSE}
this = ResourceY
[ResourceX]
filename = A.DDS
[ResourceY]
filename = b.dds
"""))
        self.assertEqual({k: v.name for k, v in r.meshes[0].textures.items()}, {"NormalMap": "a.dds", "Diffuse": "b.dds"})

    def test_cannot_read_outside_mod_folder(self):
        stride, n = write(self.dir.parent, "Body")
        r = analyze(self.ini(SIMPLE.format(blend=BLEND, ib=IB, draws=f"drawindexed = {n}, 0, 0")
                             + resources("Body", stride, folder="..\\")))
        self.assertEqual(r.meshes, [])
        self.assertTrue(any("outside the mod folder" in w for w in r.warnings))

    def test_broken_files_do_not_crash(self):
        stride, n = write(self.dir, "Body")
        p = self.dir / "BodyPosition.buf"
        p.write_bytes(p.read_bytes()[:40 * 100 + 7])
        r = analyze(self.ini(SIMPLE.format(blend=BLEND, ib=IB, draws=f"drawindexed = {n}, 0, 0") + resources("Body", stride)))
        self.assertTrue(r.meshes and any("dropped" in w for w in r.warnings))
        r = analyze(self.ini("[A\n]]\nif\nelse\nendif\nendif\n[CommandListX]\nrun = CommandListX\n[TextureOverrideQ]\nhash=1\nrun=CommandListX"))
        self.assertEqual(r.meshes, [])

    def test_texture_only_mod_is_explained(self):
        r = analyze(self.ini("[TextureOverrideT]\nhash = 1\nthis = ResourceT\n[ResourceT]\nfilename = t.dds"))
        self.assertIn("texture-only", r.warnings[-1])


class Blend(unittest.TestCase):
    def test_stride_8_formats(self):
        rigid = np.tile(np.array([5, 1], "<u4"), (9, 1)).view("u1").reshape(9, 8)
        w, i, _ = B.decode_blend(rigid)
        self.assertEqual((w.sum(), i.max()), (9, 5))
        zero = np.tile(np.array([0, 1], "<u4"), (9, 1)).view("u1").reshape(9, 8)
        self.assertEqual(B.decode_blend(zero)[0].sum(), 9)
        packed = np.tile(np.array([200, 55, 0, 0, 7, 2, 0, 0], "u1"), (9, 1))
        w, i, _ = B.decode_blend(packed)
        self.assertAlmostEqual(float(w[0].sum()), 1, 5)
        self.assertEqual(i[0].tolist(), [7, 2, 0, 0])


class OtherGames(Base):
    def character(self, layout, game):
        stride, n = write(self.dir, "Body", layout=layout)
        text = f"""[TextureOverrideBodyPosition]
hash = 00000001
vb0 = ResourceBodyPosition
[TextureOverrideBodyBlend]
hash = 00000002
vb1 = ResourceBodyBlend
[TextureOverrideBodyTexcoord]
hash = 00000003
vb1 = ResourceBodyTexcoord
[TextureOverrideBodyHead]
hash = 00000004
match_first_index = 0
ib = ResourceBodyIB
drawindexed = {n}, 0, 0
"""
        return analyze(self.ini(text + resources("Body", stride)), game=game)

    def test_genshin_and_star_rail(self):
        for game, layout in (("gi", "C4 T8"), ("gi", "C4 T8 T8"), ("sr", "C4 T4"), ("sr", "C4 T4 T4"),
                             ("sr", "C4 T8 T8")):
            r = self.character(layout, game)
            self.assertEqual((r.game.key, [" ".join(t for _, t, _ in m.texcoord) for m in r.meshes]), (game, [layout]))
            self.assertEqual(r.meshes[0].group_count, 4)

    def test_genshin_weapon_is_one_buffer(self):
        pos, nrm, tan, uv, faces = grid()
        half = np.hstack([pos, np.ones((len(pos), 1), "f4")]).astype("<f2")
        n4 = np.round(np.hstack([nrm, np.zeros((len(pos), 1))]) * 127).astype("i1")
        col = np.full((len(pos), 4), 200, "u1")
        cols = [half, n4, col, uv.astype("<f2"), uv.astype("<f2"), np.round(tan * 127).astype("i1")]
        np.hstack([np.ascontiguousarray(c).view("u1").reshape(len(pos), -1) for c in cols]).tofile(self.dir / "S.buf")
        faces.astype("<u4").tofile(self.dir / "S.ib")
        r = analyze(self.ini(f"""[TextureOverrideSword]
hash = 00000001
vb0 = ResourceSword
[TextureOverrideSwordHead]
hash = 00000002
match_first_index = 0
ib = ResourceSwordIB
drawindexed = {faces.size}, 0, 0
[ResourceSword]
type = Buffer
stride = 28
filename = S.buf
[ResourceSwordIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = S.ib
"""), game="gi")
        (m,) = r.meshes
        np.testing.assert_allclose(m.positions, pos, atol=1e-3)
        np.testing.assert_allclose(next(a for k, _, a in m.texcoord if k == "TEXCOORD"), uv, atol=1e-3)
        self.assertIsNone(m.weights)

    def test_endfield_blend(self):
        # 2 weights: only the ini says whether 4 bytes or 2 x 2 bytes of bone numbers follow
        w = np.tile(np.array([49151, 16384], "<u2"), (50, 1))
        eight = np.tile(np.array([3, 1, 0, 0], "u1"), (50, 1))
        got = B.ef_blend(np.hstack([w.view("u1").reshape(50, 4), eight]), "DXGI_FORMAT_R16G16_UNORM")
        self.assertEqual(got[1][0, :2].tolist(), [3, 1])
        wide = np.tile(np.array([300, 7, 0, 0], "<u2"), (50, 1)).view("u1").reshape(50, 8)
        got = B.ef_blend(np.hstack([w.view("u1").reshape(50, 4), wide]), "R16G16_UNORM")
        self.assertEqual((got[1][0, :2].tolist(), round(float(got[0][0, 0]), 2)), ([300, 7], .75))
        wide = np.tile(np.array([300, 7], "<u2"), (50, 1)).view("u1").reshape(50, 4)
        self.assertEqual(B.ef_blend(np.hstack([w.view("u1").reshape(50, 4), wide]))[1][0].tolist(), [300, 7])


    def test_endfield_one_bone(self):
        raw = np.tile(np.array([478, 0, 0, 0], "<u2"), (9, 1)).view("u1").reshape(9, 8)
        w, i = B.ef_blend(raw, "DXGI_FORMAT_R16G16B16A16_UINT")
        self.assertEqual((i.max(), i.min(), w.min(), w.shape), (478, 478, 1, (9, 1)))

    def test_rabbitfx_textures(self):
        write(self.dir, "Body")
        (self.dir / "a.dds").write_bytes(b"DDS ")
        (self.dir / "b.dds").write_bytes(b"DDS ")
        r = analyze(self.ini("""[TextureOverrideComponent3]
hash = 11111111
ib = ResourceIB
vb0 = ResourceP
Resource\\RabbitFX\\Diffuse = ref ResourceA
Resource\\RabbitFX\\Normalmap = ref ResourceB
drawindexed = 30, 0, 0
[ResourceIB]
filename = Body.ib
format = DXGI_FORMAT_R32_UINT
[ResourceP]
stride = 40
filename = BodyPosition.buf
[ResourceA]
filename = a.dds
[ResourceB]
filename = b.dds
"""), game="ww")
        self.assertEqual({k: v.name for k, v in r.meshes[0].textures.items()}, {"Diffuse": "a.dds", "NormalMap": "b.dds"})

    def test_endfield_ini(self):
        """Structure of real EFMI Tools mods: explanations, far-away copies and texture names."""
        pos, nrm, tan, uv, faces = grid()
        n = len(pos)
        up = np.full((n, 1), 1 << 30, "<u4").view("u1").reshape(n, 4)  # normal 0 0 1
        np.hstack([pos.view("u1").reshape(n, 12), up]).tofile(self.dir / "VB0.buf")
        uv.astype("<f4").tofile(self.dir / "VB1.buf")
        np.tile(np.array([65535, 0], "<u2"), (n, 1)).tofile(self.dir / "VB2.buf")
        faces.astype("<u4").tofile(self.dir / "IB.buf")
        for name, size, fmt in (("c=0-3 f=BC7_UNORM_SRGB t=1 d=2", 64, 99), ("c=0 f=BC7_UNORM_SRGB t=3 d=4", 8, 99),
                                ("c=0-3 f=BC7_UNORM t=5 d=6", 128, 98)):
            head = np.zeros(37, "<u4")
            head[0], head[3], head[4], head[21], head[32] = 0x20534444, size, size, 0x30315844, fmt
            head.tofile(self.dir / f"{name}.dds")
        res = "".join(f"[Resource_Component0_{k}]\ntype = Buffer\nstride = {s}\n{x}filename = {k}.buf\n" for k, s, x in (
            ("VB0", 16, ""), ("VB1", 8, ""), ("VB2", 4, "format = DXGI_FORMAT_R16_UINT\n"),
            ("IB", 4, "format = DXGI_FORMAT_R32_UINT\n")))
        body = """[Constants]
global $required_efmi_version = 1.51
global $lod_level = 0
[TextureOverride_Component0]
hash = 00000001
CommandList\\EFMIv1\\Callback_Component_DrawCustom = ref CommandList_Draw_Component0
run = CommandList\\EFMIv1\\OverrideComponent
[CommandList_Draw_Component0]
ib = ref Resource_Component0_IB
if $lod_level == 0
    vb0 = ref Resource_Component0_VB0
    vb1 = ref Resource_Component0_VB1
    vb2 = ref Resource_Component0_VB2
endif
TEX
; Draw object "Dress":
; Spatial identification allows to use different resources for each instance
drawindexed = 300, 0, 0
; Everything in this component is drawn with a single call
if $lod_level == 1
    drawindexed = 30, 0, 0
else
    drawindexed = 60, 300, 0
endif
[ResourceTexture0]
filename = c=0 f=BC7_UNORM_SRGB t=3 d=4.dds
[ResourceTexture1]
filename = c=0-3 f=BC7_UNORM_SRGB t=1 d=2.dds
[ResourceTexture2]
filename = c=0-3 f=BC7_UNORM t=5 d=6.dds
"""
        bound = "".join(f"ps-t[FilterTexture{k}] = ref ResourceTexture{k}\n" for k in range(3))
        r = analyze(self.ini(body.replace("TEX", bound) + res))
        self.assertEqual((r.game.key, [(m.label, len(m.faces), m.active) for m in r.meshes]),
                         ("ef", [("Dress", 100, True), ("", 20, True)]))
        self.assertEqual({m.textures["Diffuse"].name[:5] for m in r.meshes}, {"c=0-3"})
        r = analyze(self.ini(body.replace("TEX", "") + res))
        self.assertEqual(r.meshes[0].textures["Diffuse"].name[:5], "c=0 f")


# ------------------------------------------------------------------ EFF

def u64text(text):
    return struct.pack("<Q", len(text)) + text.encode()


def text7(text):
    return bytes([len(text)]) + text.encode()


def effres(kind, data, game=b""):
    meta = u64text("META")
    if kind == 1:
        meta += struct.pack("<QQ", len(game), len(data)) + u64text("0" * 64)
    return struct.pack("<16sIIQQ32s", b"EFF_AUTHOR_FILE3", 3, kind, len(meta), len(game + data), b"") + meta + game + data


def eff_mesh(compress, bones=("Root", "Root/Hip")):
    pos, nrm, tan, uv, faces = grid()
    n = len(pos)

    def arr(a):
        return struct.pack("<i", a.size) + a.tobytes()

    bind = np.eye(4, dtype="f4")
    bind[2, 3] = -1  # the hip is 1 m up
    skin = np.zeros((n, 8), "f4")
    skin[:, :2] = .75, .25
    skin.view("u4")[:, 4:6] = 1, 0
    empty = struct.pack("<i", 0)
    body = b"EFFMESH\0" + struct.pack("<i", 6) + text7("axes") + text7("source") + text7("name")
    body += struct.pack("<i", n) + arr(pos) + arr(nrm) + arr(tan) + empty + arr(uv) + empty * 7
    body += arr(faces.astype("<u4")) + struct.pack("<i6I", 1, 0, 0, faces.size, 0, 0, n)
    body += struct.pack("<i", n) + skin.tobytes() + struct.pack("<i", 2) + np.eye(4, dtype="f4").tobytes() + bind.tobytes()
    body += empty + struct.pack("<i", 2) + b"".join(map(text7, bones)) + empty * 2 + struct.pack("<i", 2) + empty * 2
    body += struct.pack("<iI9f", 1, 5, 0, 0, .5, *[0] * 6)
    body += struct.pack("<i", 1) + text7("Smile") + struct.pack("<II3B", 0, 1, 0, 0, 0)
    body += struct.pack("<i", 1) + text7("Smile") + struct.pack("<III", 1, 0, 1) + struct.pack("<if", 1, 100) + empty
    if compress:
        body = b"EFFMESH\0" + struct.pack("<ii", 7, len(body)) + zlib.compress(body)
    return effres(1, body, b"what the game loads")


def eff_skeleton():
    out = b"EFFSKA1\0" + struct.pack("<II", 2, 2) + struct.pack("<H", 4) + b"axes"
    for name, parent, y in (("Root", -1, 0.0), ("Root/Hip", 0, 1.0)):  # Y is up here
        out += struct.pack("<H", len(name)) + name.encode()
        out += struct.pack("<i10fB", parent, 0, y, 0, 0, 0, 0, 1, 1, 1, 1, 1)
    return effres(8, out)


EFF_INI = """[Mod]
format=3
id=Test
[Texture_D]
dds=textures/d.dds
[Material_A]
path=materials/a.effres
texture._BaseMap=Texture_D
[Mesh_A]
path=meshes/a.effres
skeleton=Rig_X
[Mesh_B]
path=meshes/b.effres
[PartBody_0123456789]
mesh=Mesh_A
material=Material_A
shape.Smile=$smile
[PartCoat_abcdef0123]
mesh=Mesh_B
visible=(($Coat == 1) || ($Coat == 2))
[PartOld]
mesh=Mesh_B
[SkeletonRig_X]
type=skeleton
path=skeletons/x.effres
[KeySwitch1]
key=F1
type=cycle
$Coat=0,1,2
label=coat
[Parameter1]
variable=$Coat
default=0
[Parameter2]
variable=$smile
default=0.5
[ReplaceX]
target.path=assets/x.asset
target.asset=X
parts=PartBody_0123456789,PartCoat_abcdef0123
"""


class EffBase(Base):
    def eff(self, text=EFF_INI):
        for name, data in (("meshes/a", eff_mesh(True)), ("meshes/b", eff_mesh(False)), ("skeletons/x", eff_skeleton())):
            p = self.dir / (name + ".effres")
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(data)
        (self.dir / "textures").mkdir(exist_ok=True)
        (self.dir / "textures" / "d.dds").write_bytes(b"DDS " + bytes(200))
        return self.ini(text)


class Eff(EffBase):
    def test_model(self):
        r = analyze(self.eff())
        self.assertEqual(r.warnings, [])
        self.assertEqual([(m.part, m.active, m.condition) for m in r.meshes],
                         [("Body", True, ""), ("Coat", False, "coat == 1 || coat == 2"), ("Old", False, "")])
        body = r.meshes[0]
        pos, _, _, uv, faces = grid()
        np.testing.assert_array_equal(body.positions, pos)
        np.testing.assert_array_equal(body.faces, faces)
        np.testing.assert_array_equal(body.texcoord[0][2], uv)
        self.assertEqual(body.textures["Diffuse"].name, "d.dds")
        self.assertEqual(body.bone_names, ["Root", "Hip"])
        self.assertEqual(body.shape_values, {"Smile": 0.5})
        # the skeleton file and the mesh agree on where the hip is
        for rig in ("Rig_X", "Skeleton"):
            np.testing.assert_allclose(r.rigs[rig]["Root/Hip"][2], (0, 0, 1), atol=1e-6)
        self.assertEqual(len(analyze(self.dir / "mod.ini", all_variants=False).meshes), 1)

    def test_problems_are_explained(self):
        self.assertIn("old EFF version", analyze(self.eff("[Mod]\nformat=2\n[MeshA]\npath=a.effres\n")).warnings[0])
        r = analyze(self.eff(EFF_INI.replace("meshes/a.effres", "../../x.effres")))
        self.assertIn("outside", " ".join(r.warnings))
        good = eff_mesh(True)
        ini = self.eff()
        for bad in (b"", good[:200], good[:-9], b"EFF_AUTHOR_FILE3" + b"\xff" * 300, effres(1, b"EFFMESH\0\6\0\0\0\xff"),
                    good[:-20] + bytes(20)):
            (self.dir / "meshes/a.effres").write_bytes(bad)
            r = analyze(ini)
            self.assertEqual((len(r.meshes), len(r.warnings)), (2, 1), bad[:20])


class Packs(Base):
    def outfit(self, name, offset):
        d = self.dir / name
        d.mkdir()
        stride, n = write(d, "Body", offset=offset)
        (d / "Body.ini").write_text(f"namespace = Pack\\{name}\n" + SIMPLE.format(
            blend=BLEND, ib=IB, draws=f"if $\\Pack\\Master\\swap == {offset}\ndrawindexed = {n}, 0, 0\nendif")
            + resources("Body", stride), "utf-8")

    def test_master_ini(self):
        """The master only holds the variable; each outfit has its own ini."""
        for k, name in enumerate("AB"):
            self.outfit(name, k)
        r = analyze(self.ini(r"""namespace = Pack\Master
[Constants]
global persist $swap = 1
[KeySwap]
key = k
type = cycle
$swap = 0,1
[TextureOverrideAny]
hash = 12345678
run = CommandList\Pack\A\None
run = CommandList\Pack\B\None
""", "Master.ini"))
        got = sorted((round(float(m.positions[:, 0].min())), m.active) for m in r.meshes)
        self.assertEqual(got, [(0, False), (1, True)])

    def zip(self, files, name="Some mod.zip"):
        p = Path(self.tmp.name) / name
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            for k, v in files.items():
                z.writestr(k, v)
        return p

    def test_zip(self):
        stride, n = write(self.dir, "Body")
        files = {f"模组/{p.name}": p.read_bytes() for p in self.dir.iterdir()}
        files["模组/mod.ini"] = SIMPLE.format(blend=BLEND, ib=IB, draws=f"drawindexed = {n}, 0, 0") + resources("Body", stride)
        files |= {"DISABLED old/x.ini": "[Constants]", "run.exe": b"MZ", "a.py": b"boom"}
        p = self.zip(files)
        (ini,) = Z.find_inis(p)
        self.assertEqual(len(analyze(ini).meshes), 1)
        self.assertEqual(Z.find_inis(p), [ini])  # reused, not unpacked twice
        root = p.with_name("Some mod_unpacked")
        self.assertFalse([f for f in root.rglob("*") if f.suffix in (".exe", ".py")])
        self.assertEqual(len([d for d in p.parent.iterdir() if "unpacked" in d.name]), 1)

    def test_bad_archives(self):
        for bad in ("../evil.ini", "a/../../evil.ini", "C:/evil.ini"):
            with self.assertRaises(ValueError):
                Z.find_inis(self.zip({bad: "x"}))
        self.assertFalse(list(Path(self.tmp.name).rglob("evil.ini")))
        with self.assertRaisesRegex(ValueError, "no mod .ini"):
            Z.find_inis(self.zip({"readme.txt": "x"}))
        (Path(self.tmp.name) / "b.zip").write_bytes(b"nope")
        with self.assertRaisesRegex(ValueError, "damaged"):
            Z.find_inis(Path(self.tmp.name) / "b.zip")


# Mod/{mod.ini, a.buf, empty.ib, run.exe}, and the same with a password
SEVEN = (
    "N3q8ryccAATQi0g8pwAAAAAAAAAiAAAAAAAAAG0Ky7XgACYAHl0AMJiIqgI+lM8n5ULCYpjCq9Fr73AFoOdAdgmSEHEQAAAAgTMH"
    "rg/QaX28nz9HQQWHhqNBlzuuadIfOBXb13R9i8DNslf7SLGwkMF0JIkl4AnTSRsq5CyqQe4PqcFwfSqpfsu8G8JraJtwUYQDVeio"
    "3DJp4ieTE4sraxuEDERBPCXsc6CNnNK+EOa8sPcrFUzS2yom6lJgrH5XzodoyNlcwBcGJgEJgIEABwsBAAEjAwEBBV0AEAAADIDC"
    "CgEkWO5pAAA=")
LOCKED = (
    "N3q8ryccAASEB0f94AAAAAAAAAA+AAAAAAAAAFNlihDYRLjgj8VhKaY4unGKJCVwbknwGFDvN3ZaLT73O4UG4onn2Lsl++RJTlZQ"
    "O2dd7/OyWKTJVbbhqBXEC7uwfhVzM+nseygYsEkc8j5mZVCR2ShfabrX0ZD2zmFdK0RqwlPbmSHGuk9d+hfRpJlJXhJspkm7G8zG"
    "DfMtYoWfoJnjOcR55SeZ6WblS92mS50pO+rrhyFFVFjWCFull7zfJz7IhDgiO+Vhz9f+D500JzWWeVdwLsK1CfGRJoSrEBwrtVhv"
    "PIiOOkbpxS08lXHqizJvJZNkq6XTHN6lG3mnK8il2BcGMAEJgLAABwsBAAIkBvEHARJTD335/NQjKyVhxtWHL/80BpsjAwEBBV0A"
    "EAAAAQAMgKmBAgoBoMIL9AAA")


def stored_rar(files):
    """A RAR 5 archive without compression."""
    def vint(n):
        out = b""
        while n > 127:
            out, n = out + bytes([n & 127 | 128]), n >> 7
        return out + bytes([n])

    def block(body):
        body = vint(len(body)) + body
        return struct.pack("<I", zlib.crc32(body)) + body

    out = b"Rar!\x1a\7\1\0" + block(b"\1\0\0")
    for name, data in files.items():
        name = name.encode()
        out += block(b"\2\2" + vint(len(data)) + b"\4" + vint(len(data)) + vint(0o100644) + struct.pack("<I", zlib.crc32(data))
                     + b"\0\1" + vint(len(name)) + name) + data
    return out + block(b"\5\0\0")


class Archives(Base):
    FILES = {"Mod/mod.ini": b"[TextureOverrideX]\n", "Mod/a.buf": b"abc" * 6, "Mod/empty.ib": b""}

    def check(self, path):
        inis = Z.find_inis(path)
        self.assertEqual([p.name for p in inis], ["mod.ini"])
        root = inis[0].parent.parent
        self.assertEqual({p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()},
                         self.FILES)
        self.assertEqual(Z.find_inis(path), inis)  # not unpacked twice
        self.assertEqual(list(self.dir.glob("*.part")), [])

    def save(self, name, data):
        (self.dir / name).write_bytes(data)
        return self.dir / name

    def test_7z(self):
        data = base64.b64decode(SEVEN)
        self.check(self.save("mod.7z", data))
        self.check(self.save("wrong name.zip", data))
        with self.assertRaisesRegex(ValueError, "password"):
            Z.find_inis(self.save("p.7z", base64.b64decode(LOCKED)))
        for n in range(0, len(data), 7):
            with self.assertRaisesRegex(ValueError, "damaged"):
                Z.find_inis(self.save("cut.7z", data[:n]))

    def test_rar(self):
        tools = [t for t in Z._tools() if t[0] != "tar" or "bsdtar" in Z._output([t[1], "--version"])[0]]
        if not tools:
            self.skipTest("no RAR unpacker here")
        self.check(self.save("mod.rar", stored_rar({**self.FILES, "Mod/run.exe": b"MZ"})))
        real = Z._tools
        self.addCleanup(setattr, Z, "_tools", real)
        for n, tool in enumerate(tools):
            with self.subTest(tool=tool):
                Z._tools = lambda: [tool]
                self.check(self.save(f"t{n}.rar", stored_rar({**self.FILES, "Mod/run.exe": b"MZ"})))
                with self.assertRaises(ValueError):
                    Z.find_inis(self.save(f"evil{n}.rar", stored_rar({"../evil.ini": b"x"})))
                for size in range(8, len(stored_rar(self.FILES)) - 6, 5):
                    with self.assertRaisesRegex(ValueError, "damaged"):
                        Z.find_inis(self.save("cut.rar", stored_rar(self.FILES)[:size]))
        self.assertFalse(list(Path(self.tmp.name).rglob("evil.ini")))
        with self.assertRaisesRegex(ValueError, "password"):  # encrypted file list
            Z.find_inis(self.save("p.rar", b"Rar!\x1a\7\1\0" + b"0000" + bytes([5, 4, 0, 0, 0, 0])))
        old = b"Rar!\x1a\7\0" + struct.pack("<HBHH6x", 0, 0x73, 0x80, 13)
        with self.assertRaisesRegex(ValueError, "password"):  # RAR 4
            Z.find_inis(self.save("p4.rar", old))
        Z._tools = lambda: []
        with self.assertRaisesRegex(ValueError, "Install"):
            Z.find_inis(self.save("none.rar", stored_rar(self.FILES)))


@unittest.skipUnless(bpy, "needs Blender's bpy module")
class Blender(EffBase):
    @classmethod
    def setUpClass(cls):
        import migoto_mod_importer
        migoto_mod_importer.register()
        cls.addClassCleanup(migoto_mod_importer.unregister)

    def load(self, **kw):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        stride, n = write(self.dir, "Body")
        # add the first triangle again, flipped: a double-sided face
        ib = np.fromfile(self.dir / "Body.ib", "<u4")
        np.concatenate([ib, ib[:3][::-1]]).tofile(self.dir / "Body.ib")
        ini = self.ini(SIMPLE.format(blend=BLEND, ib=IB, draws=f"""drawindexed = {n + 3}, 0, 0
if $x == 1
; Extra
drawindexed = 30, 0, 0
endif""") + "[Constants]\nglobal $x = 0\n" + resources("Body", stride))
        self.assertEqual(bpy.ops.import_scene.migoto_mod(filepath=str(ini), **kw), {"FINISHED"})
        return n

    def test_objects(self):
        n = self.load()
        o = bpy.data.objects["AnbyBodyA"]
        self.assertEqual(len(o.data.polygons), n // 3 + 1)
        self.assertEqual([u.name for u in o.data.uv_layers], ["TEXCOORD.xy", "TEXCOORD1.xy", "TEXCOORD2.xy"])
        self.assertEqual([g.name for g in o.vertex_groups], list("0123"))
        self.assertAlmostEqual(o.vertex_groups["3"].weight(0), .75)
        self.assertTrue(bpy.data.objects["Extra"].hide_get())
        self.assertEqual(len(bpy.data.objects["AnbyBodyB"].data.vertices), 0)
        self.assertLess(max(v.co.x for v in o.data.vertices), 0)  # mirrored like XXMI Tools
        self.assertGreater(o.data.corner_normals[0].vector.z, .99)
        self.assertGreater(o.data.polygons[0].normal.z, 0)

    def test_eff(self):
        for armature in (True, False):
            bpy.ops.wm.read_factory_settings(use_empty=True)
            ini = self.eff(EFF_INI.replace("dds=", "none="))
            self.assertEqual(bpy.ops.import_scene.migoto_mod(filepath=str(ini), armature=armature), {"FINISHED"})
            body = bpy.data.objects["Body"]
            self.assertEqual([g.name for g in body.vertex_groups], ["Root", "Hip"])
            self.assertEqual(body.data.shape_keys.key_blocks["Smile"].value, 0.5)
            self.assertTrue(bpy.data.objects["Coat"].hide_get())
            self.assertEqual(len(bpy.data.armatures), 2 if armature else 0)
            if armature:
                rig = body.modifiers["Armature"].object
                np.testing.assert_allclose(rig.data.bones["Hip"].head_local, (0, 0, 1), atol=1e-6)
                self.assertEqual(rig.data.bones["Hip"].parent.name, "Root")

    def test_merge(self):
        self.load(merge=True, variants="DEFAULT")
        self.assertNotIn("Extra", bpy.data.objects)
        self.assertEqual(len(bpy.data.objects["AnbyBodyA"].data.vertices), 144)


if __name__ == "__main__":
    unittest.main()
