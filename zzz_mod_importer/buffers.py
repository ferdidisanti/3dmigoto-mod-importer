# SPDX-License-Identifier: GPL-3.0-or-later
"""Decoding of the raw vertex/index buffers found in ZZZ mods.

A mod .ini stores only the *stride* of each buffer, not what the bytes mean.
Position and Blend are fixed; Texcoord varies per mesh, so its layout comes from
(1) the hash database, (2) the layouts the game is known to use for that stride,
checked against the data so an unusual exporter's layout can still win.
"""
import numpy as np

# token -> (semantic, numpy dtype, components, DXGI format)
TOKENS = {
    "C4": ("COLOR", "u1", 4, "R8G8B8A8_UNORM"),
    "C16": ("COLOR", "<f4", 4, "R32G32B32A32_FLOAT"),
    "T4": ("TEXCOORD", "<f2", 2, "R16G16_FLOAT"),
    "T8": ("TEXCOORD", "<f4", 2, "R32G32_FLOAT"),
}
SIZE = {"C4": 4, "C16": 16, "T4": 4, "T8": 8}

# First entry per stride: used by every matching vanilla mesh (see tools/build_db.py).
# Others: layouts seen in mods from other/older exporters.
TEXCOORD_LAYOUTS = {
    4: ["T4"],
    8: ["C4 T4"],
    12: ["C4 T4 T4", "C4 T8"],
    16: ["C4 T4 T8", "C4 T8 T4"],
    20: ["C4 T4 T8 T4", "C4 T8 T4 T4", "C4 T8 T8"],
    24: ["C4 T4 T8 T4 T4", "C4 T8 T4 T8"],
    28: ["C4 T8 T8 T8"],
    32: ["C4 T4 T8 T4 T4 T4 T4", "C16 T4 T8 T4"],
    36: ["C4 T8 T8 T8 T8", "C16 T4 T8 T4 T4"],
    44: ["C4 T8 T8 T8 T8 T8"],
    52: ["C4 T8 T8 T8 T8 T8 T8"],
}


def layout_size(layout):
    return sum(SIZE[t] for t in layout.split())


def decode_texcoord(raw, layout):
    """raw: (n, stride) uint8 -> [(name, token, float32 array)]"""
    out, off, uv = [], 0, 0
    for tok in layout.split():
        sem, dt, n, _ = TOKENS[tok]
        size = SIZE[tok]
        a = np.ascontiguousarray(raw[:, off:off + size]).view(dt).reshape(-1, n).astype(np.float32)
        if tok == "C4":
            a /= 255.0
        name = sem
        if sem == "TEXCOORD":
            name += str(uv or "")
            uv += 1
        out.append((name, tok, a))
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


def layout_score(raw, layout, tris=None):
    fields = [(n, a) for n, t, a in decode_texcoord(raw, layout) if t != "C4"]
    if not fields:
        return 1.0
    score = min(_plausible(a) for _, a in fields)
    main = next((a for n, a in fields if n == "TEXCOORD"), None)
    if tris is not None and len(tris) and main is not None:
        score -= 0.5 * _roughness(main, tris)
    return score


def generic_layout(stride):
    rest = stride - 4
    if rest < 0 or rest % 4:
        return None
    return " ".join(["C4"] + ["T4"] * (rest % 8 // 4) + ["T8"] * (rest // 8))


def guess_layout(raw, tris=None, known=None):
    """Returns (layout, how). `known` is the layout from the hash database."""
    stride = raw.shape[1]
    cands = list(TEXCOORD_LAYOUTS.get(stride, []))
    how = "vanilla layout for this stride"
    if known and layout_size(known) == stride:
        cands = [known] + [c for c in cands if c != known]
        how = "hash database"
    if not cands:
        g = generic_layout(stride)
        return (g, "generic guess, check the UVs") if g else (None, "unsupported stride")
    scores = [layout_score(raw, c, tris) for c in cands]
    best = int(np.argmax(scores))
    # Trust the expected layout unless the data clearly contradicts it
    if best and scores[best] > scores[0] + 0.15:
        return cands[best], "detected from data"
    return cands[0], how


# ------------------------------------------------------------------ position

def decode_position(raw):
    """First 40 bytes: float3 position, float3 normal, float4 tangent."""
    f = np.ascontiguousarray(raw[:, :40]).view("<f4").reshape(-1, 10)
    return f[:, :3].copy(), f[:, 3:6].copy(), f[:, 6:10].copy()


def looks_like_position(raw):
    if raw.shape[1] < 40 or not len(raw):
        return False
    _, nrm, _ = decode_position(raw[:4096])
    with np.errstate(all="ignore"):
        length = np.linalg.norm(nrm, axis=1)
    return bool(np.mean((np.abs(length - 1) < 0.05) | (length == 0)) > 0.8)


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
            total = w.sum(axis=1)
            good = np.isfinite(total) & (np.abs(total - 1) < 0.1) | (total == 0)
        if len(raw) and good.mean() > 0.8 and (not used.size or used.max() < 4096):
            return w, i, sems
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
