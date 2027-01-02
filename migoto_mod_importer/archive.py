# SPDX-License-Identifier: GPL-3.0-or-later
"""Opens mods that are still packed (.zip, .7z, .rar).

.zip and .7z are read right here. RAR is a closed format that Python cannot read, so
the unpacker of the system does that: Windows and macOS come with one. It only ever
writes to a pipe; which files reach the disk, and where, is always decided here.
"""
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib
from pathlib import Path

from .sevenzip import Damaged, Encrypted, SevenZip, Unsupported

# Only what a mod is made of; never programs or scripts
KEEP = {".ini", ".buf", ".ib", ".vb", ".fmt", ".txt", ".md", ".json", ".effres",
        ".dds", ".png", ".jpg", ".jpeg", ".tga", ".bmp"}
PACKED = (".zip", ".7z", ".rar")
MAX_BYTES = 16 * 1024 ** 3
MAX_FILES = 100_000
MAX_INIS = 60
PASSWORD = "This archive has a password. Unpack it first, then pick the .ini"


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


def _safe(name):
    """Where a packed file may go, or None if it is not part of a mod."""
    raw = name.replace("\\", "/").split("/")
    parts = [p for p in (p.rstrip(". ") for p in raw) if p]
    if not parts or Path(parts[-1]).suffix.lower() not in KEEP:
        return None
    if ".." in raw or any(c in p for p in parts for c in ':*?"<>|\0'):
        raise ValueError(f"Unsafe file name in the archive: {name!r}")
    return Path(*parts)


class _Writer:
    """Writes the files of one archive into a folder, within limits."""

    def __init__(self, folder):
        self.folder, self.total, self.count = folder, 0, 0
        self.free = shutil.disk_usage(folder.parent).free

    def add(self, path, size, pieces):
        self.total += size
        self.count += 1
        if self.total > MAX_BYTES or self.count > MAX_FILES:
            raise ValueError("This archive is too large to be a mod")
        if self.total > self.free:
            raise ValueError("Not enough disk space to unpack this archive")
        dest = self.folder / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            for piece in pieces:
                size -= len(piece)
                if size < 0:
                    raise ValueError("The archive is damaged: a file is larger than it says")
                f.write(piece)
        if size:
            raise ValueError("The archive is damaged: a file is cut off")


def _pieces(stream, size):
    while size:
        data = stream.read(min(1 << 20, size))
        if not data:
            raise EOFError
        size -= len(data)
        yield data


# ------------------------------------------------------------ zip and 7z, built in

def _zip(path, writer, same):
    try:
        with zipfile.ZipFile(path) as z:
            members = []
            for info in z.infolist():
                p = None if info.is_dir() else _safe(_name(info))
                if p:
                    if info.flag_bits & 1:
                        raise ValueError(PASSWORD)
                    members.append((p, info))
            if same([(p, i.file_size) for p, i in members]):
                return
            for p, info in members:
                with z.open(info) as src:
                    writer.add(p, info.file_size, _pieces(src, info.file_size))
    except (zipfile.BadZipFile, EOFError, zlib.error):
        raise ValueError(f"{path.name} is damaged or not a zip file") from None
    except (NotImplementedError, RuntimeError) as e:
        raise Unsupported(str(e)) from None


def _7z(path, writer, same):
    try:
        with open(path, "rb") as f:
            z = SevenZip(f)
            members = {i: (p, size) for i, (name, size) in enumerate(z.files) if (p := _safe(name))}
            if same(list(members.values())):
                return
            for i, data in z.read(members):
                writer.add(*members[i], data)
    except Encrypted:
        raise ValueError(PASSWORD) from None
    except Damaged as e:
        raise ValueError(f"{path.name} is damaged: {e}") from None


# --------------------------------------------------------- the system's unpackers

def _check_rar(path):
    """Unpackers may quietly skip what is missing from a half finished download, so
    follow the blocks of the archive to its end first. Also finds passwords."""
    cut = ValueError(f"{path.name} is damaged or not completely downloaded")
    size = path.stat().st_size
    with open(path, "rb") as f:
        def vint(data, at):
            value = shift = 0
            while True:
                if at >= len(data) or shift > 63:
                    raise cut
                value |= (data[at] & 127) << shift
                at, shift = at + 1, shift + 7
                if data[at - 1] < 128:
                    return value, at

        new = f.read(8) == b"Rar!\x1a\7\1\0"
        at = 8 if new else 7
        while at < size:
            f.seek(at)
            head = f.read(64)
            if new:
                length, start = vint(head, 4)
                f.seek(at + start)
                body = f.read(min(length, 1 << 21))
                if len(body) != length or not length:
                    raise cut
                kind, p = vint(body, 0)
                flags, p = vint(body, p)
                extra, p = vint(body, p) if flags & 1 else (0, p)
                data, p = vint(body, p) if flags & 2 else (0, p)
                if kind == 4:
                    raise ValueError(PASSWORD)
                if kind == 5:
                    return
                p = length - extra
                while kind == 2 and 0 <= p < length:
                    step, q = vint(body, p)
                    if vint(body, q)[0] == 1:
                        raise ValueError(PASSWORD)
                    p = q + step
                at += start + length + data
            else:
                if len(head) < 7:
                    raise cut
                kind, flags, length = struct.unpack("<BHH", head[2:7])
                if kind == 0x7B:
                    return
                if length < 7 or kind in (0x74, 0x7A) and len(head) < 36:
                    raise cut
                if kind == 0x73 and flags & 0x80 or kind == 0x74 and flags & 4:
                    raise ValueError(PASSWORD)
                at += length
                if flags & 0x8000 or kind == 0x74:
                    at += int.from_bytes(head[7:11], "little")
                    if kind in (0x74, 0x7A) and flags & 0x100:
                        at += int.from_bytes(head[32:36], "little") << 32
        if new or at > size:  # old archives may have no end mark
            raise cut


def _tools():
    """[(kind, program)], only from where such programs are installed. Never looks in
    the current folder, where a download could have put something."""
    if sys.platform == "win32":
        places = [os.environ.get(k) for k in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")]
        found = [("tar", os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe"))]
        for p in filter(None, places):
            found += [("7z", os.path.join(p, "7-Zip", "7z.exe")), ("unrar", os.path.join(p, "WinRAR", "UnRAR.exe"))]
        found = [(k, p) for k, p in found if os.path.isfile(p)]
    else:
        # programs started from the desktop may not get the full search path
        where = os.pathsep.join([p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p)]
                                + ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"])
        found = [(k, shutil.which(n, path=where)) for k, n in (
            ("tar", "bsdtar"), ("tar", "tar"), ("7z", "7zz"), ("7z", "7z"), ("unrar", "unrar"))]
    order = {"tar": 0, "7z": 1, "unrar": 2}
    return sorted(dict.fromkeys((k, p) for k, p in found if p), key=lambda t: order[t[0]])


def _start(args, **more):
    env = dict(os.environ)
    if sys.platform != "win32":  # else names that are not plain English get lost
        env["LC_ALL"] = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **more)


def _output(args):
    with _start(args, stderr=subprocess.DEVNULL) as p:
        text = p.stdout.read(256 << 20).decode("utf-8", "replace")
        if p.stdout.read(1):
            p.kill()
    return text, p.returncode


class _Failed(Exception):
    pass


def _by_tar(program, path, writer):
    """bsdtar can repack any archive as a tar, which Python reads."""
    if "bsdtar" not in _output([program, "--version"])[0]:
        raise _Failed("not bsdtar")
    with tempfile.TemporaryFile() as errors, _start(
            [program, "-c", "-f", "-", "--format=pax", f"@{path}"], stderr=errors) as p:
        try:
            with tarfile.open(fileobj=p.stdout, mode="r|") as t:
                for info in t:
                    # links and devices are not files, so they never get created
                    dest = _safe(info.name) if info.isreg() else None
                    if dest:
                        writer.add(dest, info.size, _pieces(t.extractfile(info), info.size))
            while p.stdout.read(1 << 20):
                pass
        except (tarfile.TarError, EOFError, OSError) as e:
            p.kill()
            p.wait()
            errors.seek(0)
            raise _Failed(errors.read(2000).decode("utf-8", "replace").strip() or str(e)) from None
        except BaseException:
            p.kill()
            raise
        if p.wait():
            errors.seek(0)
            raise _Failed(errors.read(2000).decode("utf-8", "replace").strip())
    if not writer.count:
        raise _Failed("found no files")


def _by_listing(listing, unpack, parse, writer):
    """7-Zip and UnRAR write all files in a row to the pipe; their list says which is which."""
    text, code = _output(listing)
    members = parse(text)
    if any(m[3] for m in members):
        raise ValueError(PASSWORD)
    if code or not members:
        raise _Failed("cannot be read")
    with _start(unpack, stderr=subprocess.DEVNULL) as p:
        try:
            for name, size, crc, _ in members:
                dest, check = _safe(name), 0

                def pieces():
                    nonlocal check
                    for data in _pieces(p.stdout, size):
                        check = zlib.crc32(data, check)
                        yield data

                if dest:
                    writer.add(dest, size, pieces())
                else:
                    for _ in pieces():
                        pass
                if crc is not None and check != crc:
                    raise _Failed("damaged")
            if p.stdout.read(1):
                raise _Failed("unexpected data")
        except EOFError:
            p.kill()
            raise _Failed("damaged") from None
        except BaseException:
            p.kill()
            raise
        if p.wait():
            raise _Failed("damaged")


def _number(text, base=10):
    try:
        return int(text, base)
    except (TypeError, ValueError):
        return None


def _parse_7z(text):
    out = []
    for block in text.partition("\n----------")[2].replace("\r", "").split("\n\n"):
        v = dict(re.findall(r"(?m)^([A-Z][\w ]*?) = (.*)$", block))
        if "Path" in v and v.get("Folder") != "+" and not v.get("Attributes", "").startswith("D"):
            out.append((v["Path"], _number(v.get("Size")) or 0, _number(v.get("CRC"), 16), v.get("Encrypted") == "+"))
    return out


def _parse_unrar(text):
    out = []
    for block in re.split(r"(?m)^(?=\s*Name: )", text.replace("\r", ""))[1:]:
        v = dict(re.findall(r"(?m)^\s*([A-Z][\w ]*?): (.*)$", block))
        if v.get("Type") == "File":
            out.append((v["Name"], _number(v.get("Size")) or 0, _number(v.get("CRC32"), 16),
                        "encrypted" in v.get("Flags", "")))
    return out


def _system(path, writer, again):
    with open(path, "rb") as f:
        if f.read(4) == b"Rar!":
            _check_rar(path)
    tools = _tools()
    for kind, program in tools:
        try:
            again()
            if kind == "tar":
                _by_tar(program, path, writer)
            elif kind == "7z":
                _by_listing([program, "l", "-slt", "-sccUTF-8", "-p-", "--", str(path)],
                            [program, "x", "-so", "-p-", "-bd", "--", str(path)], _parse_7z, writer)
            elif path.suffix.lower() == ".rar":
                _by_listing([program, "lt", "-p-", "-c-", "-cfg-", "-scfr", "--", str(path)],
                            [program, "p", "-inul", "-p-", "-cfg-", "--", str(path)], _parse_unrar, writer)
            else:
                continue
            return
        except (_Failed, OSError) as e:
            if isinstance(e, PermissionError) and not writer.folder.exists():
                raise
            print("[3DMigoto Mod Importer]", program, "could not unpack", path.name, "-", e)
            if re.search("(?i)password|passphrase|encrypt", str(e)):
                raise ValueError(PASSWORD) from None
    able = [k for k, p in tools if k != "tar" or "bsdtar" in _output([p, "--version"])[0]]
    # many Linux systems have a 7-Zip that was built without RAR
    install = "libarchive-tools or unrar" if sys.platform.startswith("linux") else "7-Zip"
    if able:
        raise ValueError(f"{path.name} could not be unpacked. It is damaged, has a password, or needs another "
                         f"unpacker (install {install}). Or unpack it yourself, then pick the .ini")
    raise ValueError(f"Nothing on this computer can open {path.name}. Install {install}, "
                     "or unpack it yourself, then pick the .ini")


# ------------------------------------------------------------------------- unpack

def _contents(folder):
    return {p.relative_to(folder): p.stat().st_size for p in folder.rglob("*") if p.is_file()}


def unpack(path):
    """Unpack next to the archive (Blender keeps using the textures from there)."""
    path = Path(path).resolve()
    base = path.stem.rstrip(". ") + "_unpacked"
    targets = [path.with_name(base + (f"_{n}" if n > 1 else "")) for n in range(1, 100)]
    partial = path.with_name(base + ".part")
    found = None

    def same(members):
        """The same archive was opened before, so it does not have to be unpacked again."""
        nonlocal found
        if not any(p.suffix.lower() == ".ini" for p, _ in members):
            raise ValueError("There is no mod .ini in this archive")
        for t in targets:
            if not t.exists():
                return False
            if all((t / p).is_file() and (t / p).stat().st_size == size for p, size in members):
                found = t
                return True
        return False

    def fresh():
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir()
        writer.total = writer.count = 0

    try:
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir()
        writer = _Writer(partial)
        try:
            # people rename archives, so look at what it is
            with open(path, "rb") as f:
                start = f.read(8)
            read = _7z if start.startswith(b"7z\xbc\xaf") else None if start.startswith(b"Rar!") else _zip
            try:
                if not read:
                    raise Unsupported("rar")
                read(path, writer, same)
            except Unsupported as e:
                if read:
                    print("[3DMigoto Mod Importer]", path.name, "needs the system's unpacker:", e)
                _system(path, writer, fresh)
                same(list(_contents(partial).items()))
            if found:
                return found
            target = next((t for t in targets if not t.exists()), None)
            if target is None:
                raise ValueError(f"Too many folders named {base}")
            partial.rename(target)
            return target
        finally:
            shutil.rmtree(partial, ignore_errors=True)
    except PermissionError:
        raise ValueError(f"Cannot write next to {path.name}. Move it to another folder first") from None


def is_disabled(path, root):
    return any(p.lower().startswith("disabled") for p in path.relative_to(root).parts)


def find_inis(path):
    """The .ini files to import for whatever the user picked."""
    path = Path(path)
    if path.suffix.lower() in PACKED:
        path = unpack(path)
    if not path.is_dir():
        return [path]
    inis = [p for p in path.rglob("*.ini")
            if p.name.lower() != "desktop.ini" and not is_disabled(p, path)]
    # EFF remembers toggles in a state.ini next to the mod
    folders = {p.parent for p in inis if p.name.lower() == "mod.ini"}
    inis = [p for p in inis if p.name.lower() != "state.ini" or p.parent not in folders]
    # outer files first: they may be the master of the inner ones
    return sorted(inis, key=lambda p: (len(p.parts), str(p).lower()))
