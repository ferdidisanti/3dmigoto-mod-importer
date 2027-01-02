# SPDX-License-Identifier: GPL-3.0-or-later
"""Opens mods that are still zipped."""
import shutil
import zipfile
from pathlib import Path

# Only what a mod is made of; never programs or scripts
KEEP = {".ini", ".buf", ".ib", ".vb", ".fmt", ".txt", ".md", ".json", ".effres",
        ".dds", ".png", ".jpg", ".jpeg", ".tga", ".bmp"}
MAX_BYTES = 16 * 1024 ** 3
MAX_FILES = 100_000
MAX_INIS = 60


def _name(info):
    """Zip tools on Chinese Windows store GBK names without saying so."""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return info.filename
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return info.filename


def _members(z):
    out, total = [], 0
    for info in z.infolist():
        parts = [p.rstrip(". ") for p in _name(info).replace("\\", "/").split("/")]
        parts = [p for p in parts if p]
        if info.is_dir() or not parts or Path(parts[-1]).suffix.lower() not in KEEP:
            continue
        if ".." in _name(info).replace("\\", "/").split("/") or any(c in p for p in parts for c in ':*?"<>|\0'):
            raise ValueError(f"Unsafe file name in the zip: {_name(info)!r}")
        if info.flag_bits & 1:
            raise ValueError("This zip has a password. Unpack it first, then pick the .ini")
        total += info.file_size
        out.append((Path(*parts), info))
    if total > MAX_BYTES or len(out) > MAX_FILES:
        raise ValueError("This zip is too large to be a mod")
    return out, total


def unpack(path):
    """Unpack next to the zip (Blender keeps using the textures from there)."""
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as z:
            members, total = _members(z)
            if not any(p.suffix.lower() == ".ini" for p, _ in members):
                raise ValueError("There is no mod .ini in this zip")
            for n in range(1, 100):
                target = path.with_name(path.stem.rstrip(". ") + "_unpacked" + (f"_{n}" if n > 1 else ""))
                if not target.exists():
                    break
                # the same zip was opened before
                if all((target / p).is_file() and (target / p).stat().st_size == i.file_size
                       for p, i in members):
                    return target
            else:
                raise ValueError(f"Too many folders named {target.name}")
            if total > shutil.disk_usage(path.parent).free:
                raise ValueError("Not enough disk space to unpack this zip")
            partial = target.with_name(target.name + ".part")
            shutil.rmtree(partial, ignore_errors=True)
            try:
                for p, info in members:
                    dest = partial / p
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                partial.rename(target)
            finally:
                shutil.rmtree(partial, ignore_errors=True)
            return target
    except zipfile.BadZipFile:
        raise ValueError(f"{path.name} is damaged or not a zip file") from None
    except (NotImplementedError, RuntimeError) as e:
        raise ValueError(f"Cannot unpack {path.name} ({e}). Unpack it yourself, then pick the .ini") from None
    except PermissionError:
        raise ValueError(f"Cannot write next to {path.name}. Move it to another folder first") from None


def is_disabled(path, root):
    return any(p.lower().startswith("disabled") for p in path.relative_to(root).parts)


def find_inis(path):
    """The .ini files to import for whatever the user picked."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in (".rar", ".7z"):
        raise ValueError(f"Blender cannot open {suffix} files. Unpack it first, then pick the .ini")
    if suffix == ".zip":
        path = unpack(path)
    if not path.is_dir():
        return [path]
    inis = [p for p in path.rglob("*.ini")
            if p.name.lower() != "desktop.ini" and not is_disabled(p, path)]
    # outer files first: they may be the master of the inner ones
    return sorted(inis, key=lambda p: (len(p.parts), str(p).lower()))
