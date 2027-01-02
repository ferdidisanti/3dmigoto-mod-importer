# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal .7z reader, so that nothing has to be installed.

Knows the methods 7-Zip uses for ordinary files (LZMA, LZMA2, BZip2, Deflate, stored,
with the delta and x86 filters). Anything else raises Unsupported.
"""
import bz2
import lzma
import struct
import zlib

CHUNK = 1 << 20
MAX_HEADER = 256 * 1024 * 1024


class Unsupported(Exception):
    pass


class Encrypted(Exception):
    pass


class Damaged(Exception):
    pass


class _Bytes:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def take(self, n):
        end = self.pos + n
        if end > len(self.data):
            raise Damaged("the file list is cut off")
        self.pos = end
        return self.data[end - n:end]

    def byte(self):
        return self.take(1)[0]

    def number(self):
        first, value = self.byte(), 0
        for i in range(8):
            if not first & (0x80 >> i):
                return value | (first & ((0x80 >> i) - 1)) << (8 * i)
            value |= self.byte() << (8 * i)
        return value

    def count(self):
        """A number of things that all take space in the header."""
        n = self.number()
        if n > 8 * len(self.data):
            raise Damaged("the file list makes no sense")
        return n

    def bits(self, n):
        raw = self.take((n + 7) // 8)
        return [bool(raw[i >> 3] & (0x80 >> (i & 7))) for i in range(n)]

    def digests(self, n):
        known = [True] * n if self.byte() else self.bits(n)
        return [struct.unpack("<I", self.take(4))[0] if k else None for k in known]

    def expect(self, value):
        if self.byte() != value:
            raise Damaged("the file list makes no sense")


class _Folder:
    """One compressed block, usually holding many files."""
    def __init__(self, r):
        self.coders, inputs, outputs = [], 0, 0
        for _ in range(r.count()):
            flag = r.byte()
            method = r.take(flag & 15)
            n_in, n_out = (r.count(), r.count()) if flag & 16 else (1, 1)
            props = r.take(r.count()) if flag & 32 else b""
            self.coders.append((method, props))
            inputs, outputs = inputs + n_in, outputs + n_out
        self.outputs = outputs
        self.pairs = [(r.number(), r.number()) for _ in range(outputs - 1)]
        self.packed = inputs - len(self.pairs)
        self.linear = inputs == outputs == len(self.coders)
        if self.packed > 1:
            for _ in range(self.packed):
                r.number()
        self.sizes, self.crc = [], None

    @property
    def size(self):
        fed = {out for _, out in self.pairs}
        return next((s for i, s in enumerate(self.sizes) if i not in fed), 0)

    def chain(self):
        """Coders in the order the packed data goes through them, with output sizes."""
        if any(m == b"\x06\xf1\x07\x01" for m, _ in self.coders):
            raise Encrypted
        if not self.linear:
            raise Unsupported("BCJ2")
        source = dict(self.pairs)       # coder -> the coder that feeds it
        at = next((i for i in range(len(self.coders)) if i not in source), None)
        after = {out: inp for inp, out in self.pairs}
        order = []
        while at is not None and len(order) < len(self.coders):
            order.append((*self.coders[at], self.sizes[at]))
            at = after.get(at)
        if len(order) != len(self.coders):
            raise Damaged("the file list makes no sense")
        return order


def _filter(method, props, size):
    if method == b"\x03\x01\x01" and len(props) == 5:
        d = props[0]
        if d >= 225:
            raise Damaged("bad LZMA settings")
        window = struct.unpack("<I", props[1:])[0]
        return {"id": lzma.FILTER_LZMA1, "lc": d % 9, "lp": d // 9 % 5, "pb": d // 45,
                "dict_size": max(4096, min(window, size))}
    if method == b"\x21" and len(props) == 1 and props[0] <= 40:
        window = 0xFFFFFFFF if props[0] == 40 else (2 | props[0] & 1) << (props[0] // 2 + 11)
        return {"id": lzma.FILTER_LZMA2, "dict_size": max(4096, min(window, size))}
    if method == b"\x03":
        return {"id": lzma.FILTER_DELTA, "dist": (props[0] if props else 0) + 1}
    if method in (b"\x04", b"\x03\x03\x01\x03"):
        return {"id": lzma.FILTER_X86}
    return None


def _decoder(chain):
    """An object with decompress(data, max bytes), or None for stored data."""
    if all(m == b"\0" for m, _, _ in chain):
        return None
    if len(chain) == 1 and chain[0][0] == b"\x04\x02\x02":
        return bz2.BZ2Decompressor()
    filters = [_filter(*c) for c in chain]
    if None in filters or filters[0]["id"] not in (lzma.FILTER_LZMA1, lzma.FILTER_LZMA2) or any(
            f["id"] in (lzma.FILTER_LZMA1, lzma.FILTER_LZMA2) for f in filters[1:]):
        raise Unsupported("method " + "+".join(m.hex() for m, _, _ in chain))
    try:
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=filters[::-1])
    except (lzma.LZMAError, ValueError) as e:
        raise Unsupported(str(e)) from None


def _stream(f, offset, packed, folder):
    """Yields the unpacked block in pieces, exactly folder.size bytes."""
    try:
        yield from _unpack(f, offset, packed, folder)
    except (lzma.LZMAError, zlib.error, OSError, EOFError, ValueError):
        raise Damaged("a file cannot be unpacked") from None


def _unpack(f, offset, packed, folder):
    chain, left = folder.chain(), folder.size
    f.seek(offset)

    def read():
        nonlocal packed
        data = f.read(min(CHUNK, packed))
        packed -= len(data)
        return data

    if len(chain) == 1 and chain[0][0] == b"\x04\x01\x08":
        inflate, data = zlib.decompressobj(-15), b""
        while left:
            data = data or read()
            out = inflate.decompress(data, min(CHUNK, left))
            if not out and not data:
                break
            data = inflate.unconsumed_tail
            left -= len(out)
            yield out
    else:
        decoder = _decoder(chain)
        while left:
            if decoder is None:
                out = read()[:left]
                if not out:
                    break
            else:
                data = read() if decoder.needs_input else b""
                out = decoder.decompress(data, min(CHUNK, left))
                if not out and not data and (decoder.eof or decoder.needs_input):
                    break
            left -= len(out)
            yield out
            if decoder is not None and decoder.eof:
                break
    if left:
        if left <= 4 and any(_filter(*c) == {"id": lzma.FILTER_X86} for c in chain):
            raise Unsupported("the x86 filter keeps the last bytes")
        raise Damaged("a file is cut off")


class SevenZip:
    """files: [(name, size)]; read(wanted) yields (index, iterator of bytes)"""

    def __init__(self, f):
        self.f = f
        f.seek(0)
        head = f.read(32)
        if len(head) < 32 or head[:6] != b"7z\xbc\xaf\x27\x1c":
            raise Damaged("this is not a 7z file")
        offset, size, crc = struct.unpack("<QQI", head[12:])
        if zlib.crc32(head[12:]) != struct.unpack("<I", head[8:12])[0]:
            raise Damaged("the start of the file is wrong")
        self.files, self.folders, self.where = [], [], []
        if not size:
            return
        if size > MAX_HEADER:
            raise Damaged("the file list is too large")
        f.seek(32 + offset)
        data = f.read(size)
        if len(data) != size or zlib.crc32(data) != crc:
            raise Damaged("the end of the file is missing or wrong")
        r = _Bytes(data)
        kind = r.byte()
        for _ in range(4):
            if kind != 0x17:
                break
            starts, sizes, folders, _ = self._streams(r)
            if not folders or folders[0].size > MAX_HEADER:
                raise Damaged("the file list makes no sense")
            data = b"".join(_stream(f, starts[0], sizes[0], folders[0]))
            if folders[0].crc is not None and zlib.crc32(data) != folders[0].crc:
                raise Damaged("the file list is wrong")
            r = _Bytes(data)
            kind = r.byte()
        if kind != 1:
            raise Damaged("there is no file list")
        self._header(r)

    @staticmethod
    def _streams(r):
        base, sizes, folders, subs = 0, [], [], None
        while True:
            kind = r.byte()
            if kind == 0:
                break
            if kind == 6:
                base = 32 + r.number()
                n = r.count()
                while (k := r.byte()) != 0:
                    if k == 9:
                        sizes = [r.number() for _ in range(n)]
                    elif k == 10:
                        r.digests(n)
                    else:
                        raise Damaged("the file list makes no sense")
            elif kind == 7:
                r.expect(11)
                n = r.count()
                r.expect(0)
                folders = [_Folder(r) for _ in range(n)]
                r.expect(12)
                for fo in folders:
                    fo.sizes = [r.number() for _ in range(fo.outputs)]
                while (k := r.byte()) != 0:
                    if k != 10:
                        raise Damaged("the file list makes no sense")
                    for fo, crc in zip(folders, r.digests(n)):
                        fo.crc = crc
            elif kind == 8:
                counts = [1] * len(folders)
                k = r.byte()
                if k == 13:
                    counts = [r.count() for _ in folders]
                    k = r.byte()
                subs = []
                for fo, c in zip(folders, counts):
                    part = [r.number() for _ in range(c - 1)] if k == 9 else []
                    if c:
                        if len(part) != c - 1 or sum(part) > fo.size:
                            raise Damaged("the file list makes no sense")
                        part.append(fo.size - sum(part))
                    subs.append([[s, None] for s in part])
                if k == 9:
                    k = r.byte()
                while k != 0:
                    if k != 10:
                        raise Damaged("the file list makes no sense")
                    known = [len(s) == 1 and fo.crc is not None for fo, s in zip(folders, subs)]
                    crcs = iter(r.digests(sum(len(s) for s, kn in zip(subs, known) if not kn)))
                    for s, kn in zip(subs, known):
                        for item in () if kn else s:
                            item[1] = next(crcs)
                    k = r.byte()
                for fo, s in zip(folders, subs):
                    if len(s) == 1 and s[0][1] is None:
                        s[0][1] = fo.crc
            else:
                raise Damaged("the file list makes no sense")
        if subs is None:
            subs = [[[fo.size, fo.crc]] for fo in folders]
        starts = []
        for s in sizes:
            starts.append(base)
            base += s
        if sum(fo.packed for fo in folders) > len(sizes):
            raise Damaged("the file list makes no sense")
        return starts, sizes, folders, subs

    def _header(self, r):
        starts, sizes, folders, subs = [], [], [], []
        kind = r.byte()
        if kind == 2:
            while r.byte() != 0:
                r.take(r.count())
            kind = r.byte()
        if kind == 3:
            self._streams(r)
            kind = r.byte()
        if kind == 4:
            starts, sizes, folders, subs = self._streams(r)
            kind = r.byte()
        if kind == 0:
            return
        if kind != 5:
            raise Damaged("the file list makes no sense")
        n = r.count()
        names, empty, plain = [], [False] * n, []
        while (kind := r.number()) != 0:
            body = _Bytes(r.take(r.count()))
            if kind == 0x0E:
                empty = body.bits(n)
            elif kind == 0x0F:
                plain = body.bits(sum(empty))
            elif kind == 0x11:
                body.expect(0)
                names = body.data[1:].decode("utf-16-le", "replace").split("\0")[:n]
        if len(names) != n or n - sum(empty) != sum(map(len, subs)):
            raise Damaged("the file list makes no sense")
        at = 0
        for fo in folders:
            self.folders.append((starts[at] if fo.packed else 0, sizes[at] if fo.packed else 0, fo))
            at += fo.packed
        items = iter([(i, *item) for i, s in enumerate(subs) for item in s])
        plain = iter(plain)
        for name, none in zip(names, empty):
            if none:  # a folder, or an empty file
                if next(plain, False):
                    self.files.append((name, 0))
                    self.where.append(None)
            else:
                folder, size, crc = next(items)
                self.files.append((name, size))
                self.where.append((folder, crc))

    def read(self, wanted):
        wanted = set(wanted)
        for i in sorted(wanted):
            if self.where[i] is None:
                yield i, iter(())
        for number, (start, packed, folder) in enumerate(self.folders):
            mine = [i for i, w in enumerate(self.where) if w and w[0] == number]
            last = max((i for i in mine if i in wanted), default=None)
            if last is None:
                continue
            stream = _stream(self.f, start, packed, folder)
            rest = b""

            def pieces(size, crc):
                nonlocal rest
                check = 0
                while size:
                    try:
                        rest = rest or next(stream)
                    except StopIteration:
                        raise Damaged("a file is cut off") from None
                    out, rest = rest[:size], rest[size:]
                    size -= len(out)
                    check = zlib.crc32(out, check)
                    yield out
                if crc is not None and check != crc:
                    raise Damaged("a file has changed since it was packed")

            for i in mine:
                if i > last:
                    break
                data = pieces(self.files[i][1], self.where[i][1])
                if i in wanted:
                    yield i, data
                for _ in data:  # whatever the caller left, and files nobody wants
                    pass
