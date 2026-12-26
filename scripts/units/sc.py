"""Read Supercell's SC2 sprite files (version 6, as in game 18.647) and render one export to RGBA.

Written from scratch for this repository by reading the files themselves (no code from other projects).
Only what unit icons need is implemented: exports, shapes, movieclip first frames with their matrices,
and ASTC textures in KTX 1.1 containers.

File layout, as found:

    "SC"  u32 version  u32 metadata size  metadata ...  zstd frame (the body)

The body is a run of length-prefixed FlatBuffers ("chunks"):

    0  resources: strings, frame elements (u16 child, matrix, colour triples), vertices
       (f32 x, f32 y, u16 u, u16 v), matrix banks (6 x f32: a b c d tx ty) and colour transforms
    1  exports: u16 ids and string indexes of their names
    2  text fields (40-byte structs)          3  shapes: id and commands (u32 ?, texture, vertices, first)
    4  movieclips: id, name, child ids, frames (u32 element count, u32 label), first element
    5  modifiers                              6  textures: width, height and a KTX file each

A shape command's vertices form a triangle strip; u and v are 0..65535 across the texture.
"""

from __future__ import annotations

import struct
from functools import cached_property
from pathlib import Path

import cv2
import numpy as np

ASTC = {0x93B0: 4, 0x93B1: 5, 0x93B3: 6, 0x93B4: 6, 0x93B7: 8}  # GL internal format -> block size
NONE = 0xFFFF


class Table:
    """Minimal FlatBuffers reader over one chunk."""

    def __init__(self, buf: bytes):
        self.b = buf

    def u8(self, o: int) -> int:
        return self.b[o]

    def u16(self, o: int) -> int:
        return struct.unpack_from("<H", self.b, o)[0]

    def u32(self, o: int) -> int:
        return struct.unpack_from("<I", self.b, o)[0]

    def fields(self, t: int) -> list[int]:
        """Field positions of the table at t (0 = absent)."""
        vt = t - struct.unpack_from("<i", self.b, t)[0]
        n = (self.u16(vt) - 4) // 2
        return [(t + off) if (off := self.u16(vt + 4 + 2 * i)) else 0 for i in range(n)]

    def field(self, t: int, i: int) -> int:
        fs = self.fields(t)
        return fs[i] if i < len(fs) else 0

    def ref(self, pos: int) -> int:
        return pos + self.u32(pos)

    def vector(self, pos: int) -> tuple[int, int]:
        """(first element position, length) of the vector referenced at pos."""
        v = self.ref(pos)
        return v + 4, self.u32(v)

    def string(self, pos: int) -> str:
        v = self.ref(pos)
        return self.b[v + 4:v + 4 + self.u32(v)].decode("utf-8", "replace")

    def root(self) -> int:
        return self.u32(0)


class ScFile:
    def __init__(self, data: bytes):
        import zstandard

        if data[:2] != b"SC":
            raise ValueError("not an SC file")
        start = data.find(b"\x28\xb5\x2f\xfd")
        if start < 0:
            raise ValueError("no compressed body (only SC2 files are supported)")
        body = zstandard.ZstdDecompressor().decompressobj().decompress(data[start:])
        self.chunks: list[Table] = []
        o = 0
        while o < len(body):
            n = struct.unpack_from("<I", body, o)[0]
            self.chunks.append(Table(body[o + 4:o + 4 + n]))
            o += 4 + n
        if len(self.chunks) < 7:
            raise ValueError(f"unexpected SC2 layout ({len(self.chunks)} chunks)")
        self._textures: dict[int, np.ndarray] = {}

    @classmethod
    def open(cls, path: Path) -> ScFile:
        return cls(Path(path).read_bytes())

    # --- resources ------------------------------------------------------------------------------

    @cached_property
    def _res(self) -> tuple[Table, list[int]]:
        r = self.chunks[0]
        return r, r.fields(r.root())

    @cached_property
    def strings(self) -> list[str]:
        r, f = self._res
        v, n = r.vector(f[0])
        return [r.string(v + 4 * i) for i in range(n)]

    @cached_property
    def exports(self) -> dict[str, int]:
        t = self.chunks[1]
        f = t.fields(t.root())
        ids, n = t.vector(f[0])
        names, _ = t.vector(f[1])
        return {self.strings[t.u32(names + 4 * i)]: t.u16(ids + 2 * i) for i in range(n)}

    def _by_id(self, chunk: int) -> dict[int, int]:
        t = self.chunks[chunk]
        v, n = t.vector(t.fields(t.root())[0])
        out = {}
        for i in range(n):
            e = t.ref(v + 4 * i)
            p = t.field(e, 0)
            out[t.u16(p) if p else 0] = e
        return out

    @cached_property
    def shapes(self) -> dict[int, int]:
        return self._by_id(3)

    @cached_property
    def movieclips(self) -> dict[int, int]:
        return self._by_id(4)

    def _vertices(self, first: int, n: int) -> list[tuple[float, float, int, int]]:
        r, f = self._res
        v, _ = r.vector(f[5])
        return [struct.unpack_from("<ffHH", r.b, v + 12 * (first + k)) for k in range(n)]

    def _elements(self, first: int, n: int) -> list[tuple[int, int, int]]:
        r, f = self._res
        v, _ = r.vector(f[4])
        return [struct.unpack_from("<3H", r.b, v + 2 * (first + 3 * k)) for k in range(n)]

    def _matrix(self, index: int, bank: int = 0) -> np.ndarray:
        if index == NONE:
            return np.eye(3)
        r, f = self._res
        banks, _ = r.vector(f[6])
        b = r.ref(banks + 4 * bank)
        m, n = r.vector(r.field(b, 0))
        if index >= n:
            raise ValueError(f"matrix {index} out of range")
        a, bb, c, d, tx, ty = struct.unpack_from("<6f", r.b, m + 24 * index)
        return np.array([[a, c, tx], [bb, d, ty], [0.0, 0.0, 1.0]])

    def texture(self, index: int) -> np.ndarray:
        """BGRA image of texture `index` (decoded once)."""
        if index not in self._textures:
            import texture2ddecoder

            t = self.chunks[6]
            v, n = t.vector(t.fields(t.root())[0])
            if index >= n:
                raise ValueError(f"texture {index} out of range")
            entry = t.ref(v + 4 * index)
            sub = t.ref(t.field(entry, 1))
            ktx, _ = t.vector(t.field(sub, 4))
            head = struct.unpack_from("<13I", t.b, ktx + 12)
            fmt, w, h, kv = head[4], head[6], head[7], head[12]
            if fmt not in ASTC:
                raise ValueError(f"texture format {fmt:#x} not supported")
            p = ktx + 64 + kv
            size = struct.unpack_from("<I", t.b, p)[0]
            raw = texture2ddecoder.decode_astc(bytes(t.b[p + 4:p + 4 + size]), w, h, ASTC[fmt], ASTC[fmt])
            self._textures[index] = np.frombuffer(raw, np.uint8).reshape(h, w, 4)
        return self._textures[index]

    # --- rendering ------------------------------------------------------------------------------

    def _collect(self, cid: int, m: np.ndarray, out: list, depth: int = 0) -> None:
        if cid in self.shapes:
            t = self.chunks[3]
            e = self.shapes[cid]
            v, n = t.vector(t.field(e, 1))
            for k in range(n):
                _, tex, count, first = struct.unpack_from("<4I", t.b, v + 16 * k)
                vs = self._vertices(first, count)
                out.append((tex, [(m @ (x, y, 1.0))[:2] for x, y, _, _ in vs], [(u, w) for _, _, u, w in vs]))
        elif cid in self.movieclips and depth < 12:
            t = self.chunks[4]
            e = self.movieclips[cid]
            kids_pos, frames_pos, first_pos = t.field(e, 5), t.field(e, 8), t.field(e, 9)
            if not (kids_pos and frames_pos):
                return
            kv, kn = t.vector(kids_pos)
            kids = [t.u16(kv + 2 * i) for i in range(kn)]
            fv, fn = t.vector(frames_pos)
            if not fn:
                return
            count = t.u32(fv)  # first frame only: icons are still pictures
            first = t.u32(first_pos) if first_pos else 0
            for child, mat, _colour in self._elements(first, count):
                if child < len(kids):
                    self._collect(kids[child], m @ self._matrix(mat), out, depth + 1)

    def render(self, name: str) -> np.ndarray | None:
        """BGRA picture of export `name` at its own size (1 unit = 1 px), None when it draws nothing."""
        if name not in self.exports:
            raise KeyError(name)
        polys: list = []
        self._collect(self.exports[name], np.eye(3), polys)
        if not polys:
            return None
        pts = np.array([p for _, ps, _ in polys for p in ps])
        (x0, y0), (x1, y1) = pts.min(0), pts.max(0)
        w, h = int(np.ceil(x1 - x0)) + 1, int(np.ceil(y1 - y0)) + 1
        img = np.zeros((h, w, 4), np.float32)
        for tex, ps, uv in polys:
            texture = self.texture(tex)
            th, tw = texture.shape[:2]
            src = np.float32([[u / 65535 * tw, v / 65535 * th] for u, v in uv])
            dst = np.float32([[x - x0, y - y0] for x, y in ps])
            a = np.hstack([src, np.ones((len(src), 1), np.float32)])
            affine = np.linalg.lstsq(a, dst, rcond=None)[0].T.astype(np.float32)  # texture -> picture
            warped = cv2.warpAffine(texture, affine, (w, h), flags=cv2.INTER_LINEAR).astype(np.float32)
            mask = np.zeros((h, w), np.uint8)
            for k in range(len(dst) - 2):  # triangle strip
                cv2.fillConvexPoly(mask, np.int32(np.round(dst[k:k + 3])), 1)
            alpha = warped[..., 3:4] / 255 * mask[..., None]
            img = img * (1 - alpha) + warped * alpha
        return img.clip(0, 255).astype(np.uint8)
