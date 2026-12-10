"""Frame ECC for QIC-525 (and QIC-1000/2GB): 14 data blocks + 2 ECC blocks per frame.

The reference manual only says "All blocks are organized into frames consisting of 14 data or
filemark blocks followed by 2 ECC blocks" and that control byte 3 is the only control byte covered by
ECC.  Two check blocks across 16 blocks is almost certainly a byte-column Reed-Solomon code over
GF(2^8) with two check symbols, which can rebuild any two blocks whose CRC failed (erasures).

Because the exact field polynomial / root offset / symbol order / frame phase are not in the
documents we have, this module *self-calibrates*: it searches all plausible parameter sets for one
under which every fully-CRC-good frame has zero syndromes.  If none fits, ECC is disabled and the
decoder falls back to CRC-only (multi-pass reads still help).  Calibration needs >= 1 complete good
frame, which any readable QIC-525 tape provides within its first few hundred blocks.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

import numpy as np

# all 16 primitive polynomials of degree 8
PRIMITIVE_POLYS = [0x11D, 0x12B, 0x12D, 0x14D, 0x15F, 0x163, 0x165, 0x169,
                   0x171, 0x187, 0x18D, 0x1A9, 0x1C3, 0x1CF, 0x1E7, 0x1F5]


class GF:
    _cache: Dict[int, "GF"] = {}

    def __new__(cls, poly: int):
        if poly in cls._cache:
            return cls._cache[poly]
        o = super().__new__(cls)
        exp = np.zeros(512, dtype=np.int64)
        log = np.zeros(256, dtype=np.int64)
        x = 1
        for i in range(255):
            exp[i] = x
            log[x] = i
            x <<= 1
            if x & 0x100:
                x ^= poly
        exp[255:510] = exp[:255]
        o.poly, o.exp, o.log = poly, exp, log
        cls._cache[poly] = o
        return o

    def mul_alpha_pow(self, v: np.ndarray, p: int) -> np.ndarray:
        """v * alpha^p elementwise (v uint8 array)."""
        v = v.astype(np.int64)
        out = np.zeros_like(v)
        nz = v != 0
        out[nz] = self.exp[(self.log[v[nz]] + p) % 255]
        return out

    def mul(self, a: int, b: int) -> int:
        if a == 0 or b == 0:
            return 0
        return int(self.exp[(self.log[a] + self.log[b]) % 255])

    def inv(self, a: int) -> int:
        return int(self.exp[(255 - self.log[a]) % 255])

    def apow(self, p: int) -> int:
        return int(self.exp[p % 255])


@dataclass(frozen=True)
class EccParams:
    poly: int
    b: int                  # first consecutive root alpha^b, alpha^(b+1)
    reverse: bool           # symbol index i = 15-k instead of k (k = position in frame)
    cover_cb3: bool         # control byte 3 appended to the 1024 data bytes as column 1024
    phase: int              # frame starts where addr % 16 == phase

    def __str__(self):
        return (f"GF poly=0x{self.poly:03X} roots=a^{self.b},a^{self.b + 1} "
                f"order={'reversed' if self.reverse else 'natural'} cb3={'yes' if self.cover_cb3 else 'no'} "
                f"phase={self.phase}")


FRAME = 16
NDATA = 14


def _columns(blocks: Sequence, cover_cb3: bool) -> np.ndarray:
    rows = []
    for b in blocks:
        r = np.frombuffer(b.data, dtype=np.uint8)
        if cover_cb3:
            r = np.concatenate((r, np.frombuffer(b.ctl[:1], dtype=np.uint8)))
        rows.append(r)
    return np.stack(rows)  # (16, ncols)


def syndromes(mat: np.ndarray, p: EccParams) -> List[np.ndarray]:
    gf = GF(p.poly)
    S = []
    for j in (0, 1):
        acc = np.zeros(mat.shape[1], dtype=np.int64)
        for k in range(mat.shape[0]):
            i = (FRAME - 1 - k) if p.reverse else k
            acc ^= gf.mul_alpha_pow(mat[k], (p.b + j) * i)
        S.append(acc)
    return S


def erasure_fill(mat: np.ndarray, erased: Sequence[int], p: EccParams) -> np.ndarray:
    """Solve for up to two erased rows (frame positions) in place; returns filled matrix."""
    gf = GF(p.poly)
    m = mat.copy().astype(np.int64)
    for e in erased:
        m[e] = 0
    S0, S1 = syndromes(m.astype(np.uint8), p)
    pos = [((FRAME - 1 - k) if p.reverse else k) for k in erased]
    if len(erased) == 1:
        a0 = gf.apow(p.b * pos[0])
        inv = gf.inv(a0)
        m[erased[0]] = gf.mul_alpha_pow(S0.astype(np.uint8), gf.log[inv])
    elif len(erased) == 2:
        P, Q = pos
        a00, a01 = gf.apow(p.b * P), gf.apow(p.b * Q)
        a10, a11 = gf.apow((p.b + 1) * P), gf.apow((p.b + 1) * Q)
        det = gf.mul(a00, a11) ^ gf.mul(a01, a10)
        if det == 0:
            raise ValueError("singular")
        di = gf.log[gf.inv(det)]
        x = gf.mul_alpha_pow(S0.astype(np.uint8), gf.log[a11]) ^ gf.mul_alpha_pow(S1.astype(np.uint8), gf.log[a01])
        y = gf.mul_alpha_pow(S1.astype(np.uint8), gf.log[a00]) ^ gf.mul_alpha_pow(S0.astype(np.uint8), gf.log[a10])
        m[erased[0]] = gf.mul_alpha_pow(x.astype(np.uint8), di)
        m[erased[1]] = gf.mul_alpha_pow(y.astype(np.uint8), di)
    elif erased:
        raise ValueError("more than two erasures")
    return m.astype(np.uint8)


def calibrate(by_addr: Dict[int, object], max_frames: int = 3, probe_cols: int = 64) -> Optional[EccParams]:
    """Find ECC parameters that zero the syndromes of complete, CRC-good frames."""
    good = {a for a, b in by_addr.items() if b.crc_ok}
    if not good:
        return None
    addrs = sorted(good)
    best = None
    for phase in range(FRAME):
        frames = []
        for a in addrs:
            if a % FRAME == phase and all((a + k) in good for k in range(FRAME)):
                frames.append([by_addr[a + k] for k in range(FRAME)])
                if len(frames) >= max_frames:
                    break
        if not frames:
            continue
        for cover in (True, False):
            mats = [_columns(fr, cover) for fr in frames]
            # probe a subset of columns first (cheap), then confirm on all
            probes = [m[:, :probe_cols] for m in mats] + [m[:, -4:] for m in mats]
            for poly, b, rev in itertools.product(PRIMITIVE_POLYS, range(-2, 4), (False, True)):
                p = EccParams(poly, b, rev, cover, phase)
                if all(not s.any() for pm in probes for s in syndromes(pm, p)):
                    if all(not s.any() for m in mats for s in syndromes(m, p)):
                        # prefer covering cb3 (manual says CB3 is ECC protected); first hit wins
                        return p
    return best


def correct_frames(by_addr: Dict[int, object], params: EccParams, make_block) -> Dict[str, int]:
    """Fill missing / CRC-bad blocks in each frame when <= 2 are bad.  make_block(addr, data, cb3, template)."""
    stats = {"frames": 0, "corrected_blocks": 0, "uncorrectable_frames": 0}
    if not by_addr:
        return stats
    lo, hi = min(by_addr), max(by_addr)
    start = lo - ((lo - params.phase) % FRAME)
    for f0 in range(start, hi + 1, FRAME):
        members = [by_addr.get(f0 + k) for k in range(FRAME)]
        present = [m for m in members if m is not None]
        if not present:
            continue
        stats["frames"] += 1
        bad = [k for k, m in enumerate(members) if m is None or not m.crc_ok]
        if not bad:
            continue
        if len(bad) > 2:
            stats["uncorrectable_frames"] += 1
            continue
        # a frame that ends the recording may be short; only correct if the ECC blocks exist
        ncols = 1024 + (1 if params.cover_cb3 else 0)
        mat = np.zeros((FRAME, ncols), dtype=np.uint8)
        for k, m in enumerate(members):
            if m is not None and m.crc_ok:
                row = np.frombuffer(m.data, dtype=np.uint8)
                if params.cover_cb3:
                    row = np.concatenate((row, np.frombuffer(m.ctl[:1], dtype=np.uint8)))
                mat[k] = row
        filled = erasure_fill(mat, bad, params)
        template = present[0]
        for k in bad:
            data = filled[k, :1024].tobytes()
            cb3 = int(filled[k, 1024]) if params.cover_cb3 else (members[k].ctl[0] if members[k] else None)
            by_addr[f0 + k] = make_block(f0 + k, data, cb3, members[k] or template)
            stats["corrected_blocks"] += 1
    return stats
