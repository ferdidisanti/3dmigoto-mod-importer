# SPDX-License-Identifier: GPL-3.0-or-later
"""Decoding of the raw vertex/index buffers found in mods.

A mod .ini stores only the *stride* of each buffer, not what the bytes mean.
Position and Blend are mostly fixed; Texcoord varies per mesh, so its layout comes
from (1) the hash database, (2) the layouts the game is known to use for that stride
(games.py), checked against the data so an unusual exporter's layout can still win.
"""
import numpy as np

# token -> (semantic, numpy dtype, components, DXGI format)
TOKENS = {
    "C4": ("COLOR", "u1", 4, "R8G8B8A8_UNORM"),
    "C4S": ("COLOR", "i1", 4, "R8G8B8A8_SNORM"),
    "C4H": ("COLOR", "<u2", 2, "R16G16_UNORM"),
    "C16": ("COLOR", "<f4", 4, "R32G32B32A32_FLOAT"),
    "T4": ("TEXCOORD", "<f2", 2, "R16G16_FLOAT"),
    "T4U": ("TEXCOORD", "u1", 4, "R8G8B8A8_UNORM"),
    "T8": ("TEXCOORD", "<f4", 2, "R32G32_FLOAT"),
    "P12": ("POSITION", "<f4", 3, "R32G32B32_FLOAT"),
    "P8": ("POSITION", "<f2", 4, "R16G16B16A16_FLOAT"),
    "N12": ("NORMAL", "<f4", 3, "R32G32B32_FLOAT"),
    "N4": ("NORMAL", "i1", 4, "R8G8B8A8_SNORM"),
    "N4U": ("NORMAL", "u1", 4, "R8G8B8A8_UNORM"),
    "G16": ("TANGENT", "<f4", 4, "R32G32B32A32_FLOAT"),
    "G4": ("TANGENT", "i1", 4, "R8G8B8A8_SNORM"),
    "G4U": ("TANGENT", "u1", 4, "R8G8B8A8_UNORM"),
}
SIZE = {k: np.dtype(dt).itemsize * n for k, (_, dt, n, _) in TOKENS.items()}
UV_TOKENS = ("C4", "C16", "T4", "T8")      # allowed in the manual override
_SCALE = {"u1": 255.0, "i1": 127.0, "<u2": 65535.0}


def layout_size(layout):
    return sum(SIZE[t] for t in layout.split())


def decode_fields(raw, layout):
    """raw: (n, stride) uint8 -> [(name, token, float32 array)]"""
    out, off, count = [], 0, {}
    for tok in layout.split():
        sem, dt, n, _ = TOKENS[tok]
        size = SIZE[tok]
        a = np.ascontiguousarray(raw[:, off:off + size]).view(dt).reshape(-1, n).astype(np.float32)
        if dt in _SCALE:
            a /= _SCALE[dt]
        k = count[sem] = count.get(sem, -1) + 1
        out.append((sem + str(k or ""), tok, a))
        off += size
    return out


def _plausible(a):
    """Share of values that look like UVs/colours instead of misread bits."""
    with np.errstate(all="ignore"):
        m = np.abs(a)
        ok = np.isfinite(a) & (m < 64) & ((m == 0) | (m > 1e-4))
    return float(ok.mean()) if a.size else 1.0


def _roughness(a, tris):
    """UV change along edges relative to spread: ~0 for real UVs, ~1 for noise."""
    with np.errstate(all="ignore"):
        a = np.clip(np.nan_to_num(a, nan=99, posinf=99, neginf=-99), -99, 99)
        spread = np.abs(a - np.median(a, axis=0)).mean()
        if spread < 1e-6:
            return 0.0
        return float(min(1.0, np.abs(a[tris[:, 0]] - a[tris[:, 1]]).mean() / (2 * spread)))


def _unit(a):
    """Share of vectors with length 1."""
    with np.errstate(all="ignore"):
        length = np.linalg.norm(a[:, :3], axis=1)
    return float(np.mean((np.abs(length - 1) < 0.06) | (length == 0))) if len(a) else 1.0


def layout_score(raw, layout, tris=None):
    scores, main = [1.0], None
    for name, tok, a in decode_fields(raw, layout):
        if name.startswith("TEXCOORD"):
            scores.append(_plausible(a))
            main = a if main is None else main
        elif tok in ("N12", "N4", "G16", "G4"):
            scores.append(_unit(a))
        elif tok in ("N4U", "G4U"):
            scores.append(_unit(a * 2 - 1))
    score = min(scores)
    if tris is not None and len(tris) and main is not None:
        score -= 0.5 * _roughness(main, tris)
    return score


def generic_layouts(stride):
    out = []
    for head in ("C4", ""):
        rest = stride - 4 * bool(head)
        if rest > 0 and rest % 4 == 0:
            out.append([head] + ["T4"] * (rest // 4))
            out.append([head] + ["T4"] * (rest % 8 // 4) + ["T8"] * (rest // 8))
    return [" ".join(x).strip() for x in out if len(x) < 12]


def guess_layout(raw, layouts, tris=None, known=None):
    """Returns (layout, how). `layouts`: the game's {stride: [layout]} table,
    `known`: the layout from the hash database."""
    stride = raw.shape[1]
    cands = list(layouts.get(stride, []))
    how = "usual layout for this stride"
    if known and layout_size(known) == stride:
        cands = [known] + [c for c in cands if c != known]
        how = "hash database"
    if not cands:
        cands = generic_layouts(stride)
        if not cands:
            return None, "unsupported stride"
        how = "generic guess, check the UVs"
    scores = [layout_score(raw, c, tris) for c in cands]
    best = int(np.argmax(scores))
    # Trust the expected layout unless the data clearly contradicts it
    if best and scores[best] > scores[0] + 0.15:
        return cands[best], "detected from data"
    return cands[0], how


def looks_like_position(raw, layouts):
    """Has unit normals where one of the game's vertex layouts expects them."""
    stride = raw.shape[1]
    if not len(raw):
        return False
    for layout in layouts.get(stride, ["P12 N12"] if stride >= 40 else []):
        for name, tok, a in decode_fields(raw[:4096], layout):
            if name == "NORMAL" and _unit(a * 2 - 1 if tok == "N4U" else a) > 0.8 and np.any(a):
                return True
    return False


# --------------------------------------------------------------------- blend

def _blend_32(raw):
    a = np.ascontiguousarray(raw)
    return a[:, :16].copy().view("<f4").reshape(-1, 4), a[:, 16:].copy().view("<u4").reshape(-1, 4)


def _blend_16(raw):
    a = np.ascontiguousarray(raw)
    return a[:, :8].copy().view("<f4").reshape(-1, 2), a[:, 8:].copy().view("<u4").reshape(-1, 2)


def _blend_8_bytes(raw):
    # The rigid format below also has stride 8; its second field is a plain 0/1
    if (np.ascontiguousarray(raw[:, 4:]).view("<u4") <= 1).all():
        return None
    return raw[:, :4].astype(np.float32) / 255.0, raw[:, 4:].astype(np.uint32)


def _blend_8_rigid(raw):
    idx = np.ascontiguousarray(raw[:, :4]).view("<u4").reshape(-1, 1)
    return np.ones(idx.shape, np.float32), idx


W, I = "BLENDWEIGHTS", "BLENDINDICES"
BLEND_LAYOUTS = {
    32: [(_blend_32, [(W, "R32G32B32A32_FLOAT", 16), (I, "R32G32B32A32_UINT", 16)])],
    16: [(_blend_16, [(W, "R32G32_FLOAT", 8), (I, "R32G32_UINT", 8)])],
    8: [(_blend_8_bytes, [(W, "R8G8B8A8_UNORM", 4), (I, "R8G8B8A8_UINT", 4)]),
        (_blend_8_rigid, [(I, "R32_UINT", 4), (W, "R32_UINT", 4)])],
    4: [(_blend_8_rigid, [(I, "R32_UINT", 4)])],
}


def decode_blend(raw):
    """Returns (weights, indices, semantics) or None if it is not blend data."""
    for fn, sems in BLEND_LAYOUTS.get(raw.shape[1], []):
        got = fn(raw)
        if got is None:
            continue
        w, i = got
        used = i[w > 0] if w.shape == i.shape else i
        with np.errstate(all="ignore"):
            if raw.shape[1] == 32:  # some mods have weights that do not add up to 1
                good = ((w > -0.01) & (w < 1.01)).all(axis=1)
            else:
                total = w.sum(axis=1)
                good = (np.abs(total - 1) < 0.1) | (total == 0)
        if len(raw) and good.mean() > 0.8 and (not used.size or used.max() < 4096):
            return w, i, sems
    return None


# ----------------------------------------------------------- Wuthering Waves

WW_TEXCOORD = ["T4", "C4H", "T4", "T4"]


def ww_blend(raw, wide=None):
    """n bone numbers, then n weights, one byte each. Bones above 255 do not fit;
    WWMI Tools stores the real numbers in a second buffer (`wide`, 16 bit)."""
    half = raw.shape[1] // 2
    idx, w = raw[:, :half].astype(np.uint32), raw[:, half:half * 2].astype(np.float32) / 255.0
    if wide is not None and wide.size == idx.size:
        idx = wide.reshape(idx.shape).astype(np.uint32)
    return w, idx


def ww_shapekeys(offsets, ids, deltas, vertex_count):
    """{shape key number: (vertex numbers, float3 deltas)}.
    Keys come in batches: 128 list starts (the last one = the batch's total)."""
    out, base = {}, 0
    deltas = deltas[:len(deltas) // 6 * 6].reshape(-1, 6)[:, :3].astype(np.float32)
    total = min(len(ids), len(deltas))
    for batch, starts in enumerate(offsets[:len(offsets) // 128 * 128].reshape(-1, 128).astype(np.int64)):
        if (np.diff(starts) < 0).any() or base + starts[-1] > total:
            break
        for k in np.flatnonzero(np.diff(starts)):
            sel = slice(base + starts[k], base + starts[k + 1])
            ok = ids[sel] < vertex_count
            out[batch * 127 + int(k)] = ids[sel][ok].astype(np.int64), deltas[sel][ok]
        base += starts[-1]
    return out


# ------------------------------------------------------------------ Endfield

EF_VB1 = {
    4: ["T4", "C4S"],
    8: ["T8", "T4 C4S", "T4 T4"],
    12: ["T8 C4S", "C4S T8", "T8 T4", "T4 T4 C4S"],
    16: ["T8 T8", "T8 T4 C4S", "T8 C4 C4S", "T4 T4 T4 C4S"],
    20: ["T8 T8 C4S", "T8 C4S T8", "C4S T8 T8"],
    24: ["T8 T8 T8", "T8 T8 C4 C4S"],
    28: ["T8 T8 T8 C4S", "C4S T8 T8 T8"],
}
EF_VB0 = {
    24: ["P12 N12"], 28: ["P12 N12 G4"], 40: ["P12 N12 G16"],
    20: ["P12 N4 G4"],
}


def ef_packed_normal(raw):
    """10 bit octahedral normal; bit 30 is always set. None if it is not that."""
    v = np.ascontiguousarray(raw).view("<u4").ravel()
    if not len(v) or np.mean((v >> 30) & 1) < 0.99:
        return None
    x, y = ((((v >> s) & 0x3FF).astype(np.int32) + 512) % 1024 - 512 for s in (0, 10))
    x, y = x / 511.0, y / 511.0
    z = 1 - np.abs(x) - np.abs(y)
    low = z < 0
    x, y = (np.where(low, (1 - np.abs(y)) * np.sign(x), x), np.where(low, (1 - np.abs(x)) * np.sign(y), y))
    out = np.stack([x, y, z], axis=1)
    return (out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-8)).astype(np.float32)


def ef_blend(raw, fmt=""):
    """Formats differ per component: try each split of the stride into weights and
    bone numbers, and take one whose weights add up to 1. EFMI Tools writes the format
    of the first field in the ini, which settles how many weights there are."""
    stride, best = raw.shape[1], None
    only = {"R16G16B16A16_UINT": (8, "<u2"), "R8G8B8A8_UINT": (4, "u1"), "R16_UINT": (2, "<u2"), "R8_UINT": (1, "u1"),
            }.get((fmt or "").strip().upper().replace("DXGI_FORMAT_", ""))
    if only and only[0] == stride:  # bone numbers without weights: one bone per vertex
        i = np.ascontiguousarray(raw).view(only[1]).reshape(len(raw), -1)[:, :1]
        return np.ones(i.shape, np.float32), i.astype(np.uint32)
    hint = {"R16G16B16A16_UNORM": ("<u2", 4), "R16G16_UNORM": ("<u2", 2), "R16_UNORM": ("<u2", 1),
            "R8G8B8A8_UNORM": ("u1", 4), "R8G8_UNORM": ("u1", 2), "R32G32B32A32_FLOAT": ("<f4", 4),
            "R32G32B32_FLOAT": ("<f4", 3), "R32G32_FLOAT": ("<f4", 2), "R32_FLOAT": ("<f4", 1),
            }.get((fmt or "").strip().upper().replace("DXGI_FORMAT_", ""))
    for wt, scale in (("<u2", 65535.0), ("u1", 255.0), ("<f4", 1.0)):
        for it in ("<u2", "u1", "<u4"):
            for n in (4, 3, 2, 1):
                ws, size = np.dtype(wt).itemsize * n, np.dtype(it).itemsize
                rest = stride - ws
                if rest < n * size or rest > 4 * size or (hint and hint != (wt, n)):
                    continue
                for weights_first in (True,) if hint else (True, False):
                    w0, i0 = (0, ws) if weights_first else (stride - ws, 0)
                    w = np.ascontiguousarray(raw[:, w0:w0 + ws]).view(wt).reshape(-1, n) / scale
                    i = np.ascontiguousarray(raw[:, i0:i0 + n * size]).view(it).reshape(-1, n)
                    with np.errstate(all="ignore"):
                        good = np.mean(np.abs(w.sum(axis=1) - 1) < 0.02) if len(w) else 0
                    live = i[w > 0]
                    if good < 0.95 or (live.size and live.max() >= 1024):
                        continue
                    # Unused bone numbers are 0. Two byte pairs can also be read as two
                    # 16 bit numbers, but then the last bone would always be number 0.
                    spare = np.ascontiguousarray(raw[:, i0 + n * size:i0 + rest])
                    last = i[w[:, -1] > 0, -1]
                    plausible = not spare.any() and not (n > 1 and len(last) and not last.any())
                    score = (round(float(good), 2), plausible, n * size + ws, n)
                    if best is None or score > best[0]:
                        best = score, w.astype(np.float32), i.astype(np.uint32)
    if best:
        return best[1:]
    if stride in (1, 2, 4):  # one bone per vertex, no weights
        i = np.ascontiguousarray(raw[:, :min(stride, 2)]).view("u1" if stride != 2 else "<u2").reshape(len(raw), -1)[:, :1]
        return np.ones(i.shape, np.float32), i.astype(np.uint32)
    return None


# ------------------------------------------------------------------- loading

def load_vertices(path, stride):
    data = np.fromfile(path, np.uint8)
    if stride <= 0:
        raise ValueError(f"{path.name}: the ini gives no stride")
    n = len(data) // stride
    return data[:n * stride].reshape(n, stride)


def load_indices(path, fmt):
    dt = "<u2" if "R16" in (fmt or "").upper() else "<u4"
    data = np.fromfile(path, np.uint8)
    size = np.dtype(dt).itemsize
    return data[:len(data) // size * size].view(dt).astype(np.int64)
