"""Block synchronisation, GCR decode and CRC checking.

Block layout (Reference Manual 6.5):
  QIC-525/1000:   preamble | marker 1111100111 | data 1024 | control 4 (CB3,CB2,CB1,CB0) | CRC-32 | postamble
  QIC-24/120/150: preamble | marker 1111100111 | data 512  | address 4 (B0..B3)          | CRC-16 | postamble
The preamble is a run of '1' code bits (max density).  Valid GCR data never contains more than
8 consecutive ones, so "a run of >= MIN_PREAMBLE ones followed by 00111" is an unambiguous sync.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import List, Optional

import numpy as np

from . import formats as F
from .crc import _T16, _T32
from .gcr import decode_bits, FILEMARK_SYM
from .quality import score

MIN_PREAMBLE = 16


@dataclass
class Block:
    fmt: str
    capture: str
    start_tick: int
    crc_ok: bool
    gcr_errors: int
    data: bytes
    ctl: bytes
    crc_stored: int
    # parsed
    addr: int = -1
    track: int = -1
    btype: int = -1          # QIC-525: CB3 & 0xF ; QIC-150: control nibble
    filemark: bool = False
    ew: bool = False
    cell_ticks: float = 0.0
    phase_rms: float = 0.0   # timing quality (cells, RMS)
    err_p99: float = 0.0     # 99th percentile of |phase error| (cells; 0.5 = edge of the bit window)
    violations: int = 0      # flux intervals longer than 3 cells (missing pulses: weak signal or dropout)
    quality: float = 0.0     # 0..100 timing-quality score (qicflux.quality.score)
    source: str = "flux"     # flux | ecc | dpll-retry | multipass
    notes: List[str] = field(default_factory=list)
    payload: bytes = b""     # data + ctl + crc as decoded
    mask: bytes = b""        # 1 per payload byte whose GCR symbol pair was invalid
    alt: list = field(default_factory=list)   # extra aligned readings [(payload, mask)] of this pass
    crc_kx: tuple = (0, 0)   # CRC preset contribution K and xorout X (crc0 ^ K ^ X == stored)

    def summary(self) -> dict:
        d = asdict(self)
        for k in ("data", "payload", "mask", "alt"):
            d.pop(k, None)
        d["ctl"] = self.ctl.hex()
        d["crc_kx"] = list(self.crc_kx)
        for k, v in d.items():                      # numpy scalars -> plain Python for JSON
            if hasattr(v, "item"):
                d[k] = v.item()
        return d


# ----------------------------------------------------------------- vectorised CRC over many blocks
def crc_many(mat: np.ndarray, width: int) -> np.ndarray:
    """CRC (init 0, no xorout) of each row of a uint8 matrix; MSB-first table algorithm."""
    tbl = np.array(_T32 if width == 32 else _T16, dtype=np.uint64)
    mask = np.uint64((1 << width) - 1)
    sh = np.uint64(width - 8)
    c = np.zeros(mat.shape[0], dtype=np.uint64)
    for j in range(mat.shape[1]):
        idx = ((c >> sh) ^ mat[:, j].astype(np.uint64)) & np.uint64(0xFF)
        c = ((c << np.uint64(8)) & mask) ^ tbl[idx]
    return c


def _crc_of_zeros(n: int, width: int, init: int) -> int:
    """Contribution of a non-zero preset: CRC(init, msg) = CRC(0, msg) ^ CRC(init, zeros(n))."""
    tbl = _T32 if width == 32 else _T16
    mask = (1 << width) - 1
    c = init
    for _ in range(n):
        c = ((c << 8) & mask) ^ tbl[(c >> (width - 8)) & 0xFF]
    return c


class CrcVariant:
    """Auto-detects preset/xorout. The manual specifies preset all-ones and no inversion."""

    def __init__(self, width: int, nbytes: int):
        ones = (1 << width) - 1
        self.width = width
        self.cands = [("preset1", _crc_of_zeros(nbytes, width, ones), 0),
                      ("preset1+inv", _crc_of_zeros(nbytes, width, ones), ones),
                      ("preset0", 0, 0),
                      ("preset0+inv", 0, ones)]
        self.votes = [0] * len(self.cands)
        self.locked: Optional[int] = None

    def check(self, crc0: np.ndarray, stored: np.ndarray) -> np.ndarray:
        if self.locked is not None:
            _, k, x = self.cands[self.locked]
            return (crc0 ^ np.uint64(k) ^ np.uint64(x)) == stored
        oks = []
        for i, (_, k, x) in enumerate(self.cands):
            ok = (crc0 ^ np.uint64(k) ^ np.uint64(x)) == stored
            self.votes[i] += int(ok.sum())
            oks.append(ok)
        best = int(np.argmax(self.votes))
        if self.votes[best] >= 8:
            self.locked = best
        return oks[best]

    @property
    def kx(self) -> tuple:
        i = self.locked if self.locked is not None else int(np.argmax(self.votes))
        return (int(self.cands[i][1]), int(self.cands[i][2]))

    @property
    def name(self) -> str:
        return self.cands[self.locked if self.locked is not None else int(np.argmax(self.votes))][0]


# ----------------------------------------------------------------- sync search
def find_markers(bits: np.ndarray, min_pre: int = MIN_PREAMBLE) -> np.ndarray:
    """Return indices of the first payload bit after each block marker."""
    b = bits
    if len(b) < min_pre + 5:
        return np.zeros(0, dtype=np.int64)
    pat = (b[:-4] == 0) & (b[1:-3] == 0) & (b[2:-2] == 1) & (b[3:-1] == 1) & (b[4:] == 1)
    cand = np.nonzero(pat)[0]
    if len(cand) == 0:
        return cand.astype(np.int64)
    # run of ones ending at cand-1
    idx = np.arange(len(b), dtype=np.int64)
    last0 = np.maximum.accumulate(np.where(b == 0, idx, -1))
    endpos = cand - 1
    ok = endpos >= 0
    run = np.zeros(len(cand), dtype=np.int64)
    run[ok] = endpos[ok] - last0[endpos[ok]]
    # marker's own '11111' is part of that run, so require min_pre + 5
    good = cand[run >= (min_pre + 5)]
    return good + 5


class BlockDecoder:
    def __init__(self, fmt: F.Fmt, capture: str = ""):
        self.fmt = fmt
        self.capture = capture
        w = 32 if fmt.crc_len == 4 else 16
        self.crcw = w
        self.crcv = CrcVariant(w, fmt.data_len + fmt.ctl_len)

    def decode(self, bits: np.ndarray, starts: np.ndarray, one_pos: np.ndarray, one_tick: np.ndarray,
               cell: np.ndarray, err: np.ndarray) -> List[Block]:
        f = self.fmt
        nbits = f.payload_bits
        starts = starts[starts + nbits <= len(bits)]
        if len(starts) == 0:
            return []
        # avoid overlapping candidates (keep first of any that overlap a previous candidate)
        keep, last_end = [], -1
        for s in starts:
            if s >= last_end:
                keep.append(s)
                last_end = s + nbits
        starts = np.array(keep, dtype=np.int64)
        sl = starts[:, None] + np.arange(nbits)[None, :]
        raw = bits[sl]                                     # (nblk, nbits)
        out = []
        dec = np.zeros((len(starts), f.payload_bytes), dtype=np.uint8)
        badc = np.zeros(len(starts), dtype=np.int64)
        fm_like = np.zeros(len(starts), dtype=bool)
        badmask = np.zeros((len(starts), f.payload_bytes), dtype=np.uint8)
        for i in range(len(starts)):
            by, bad, words = decode_bits(raw[i])
            dec[i] = by
            badmask[i] = bad
            badc[i] = int(bad.sum())
            if f.crc_len == 2:
                dw = words[: f.data_len]
                fm_like[i] = np.mean(dw == ((FILEMARK_SYM << 5) | FILEMARK_SYM)) > 0.9
        body = dec[:, : f.data_len + f.ctl_len]
        stored = np.zeros(len(starts), dtype=np.uint64)
        for j in range(f.crc_len):
            stored = (stored << np.uint64(8)) | dec[:, f.data_len + f.ctl_len + j].astype(np.uint64)
        crc0 = crc_many(body, self.crcw)
        ok = self.crcv.check(crc0, stored)
        # timing info
        tick_at = np.interp(starts, one_pos, one_tick).astype(np.int64)
        ivl_idx = np.searchsorted(one_pos, starts)
        for i, s in enumerate(starts):
            a = ivl_idx[i]
            e = np.searchsorted(one_pos, s + nbits)
            seg = err[a:e]
            blk = Block(fmt=f.name, capture=self.capture, start_tick=int(tick_at[i]), crc_ok=bool(ok[i]),
                        gcr_errors=int(badc[i]), data=dec[i, : f.data_len].tobytes(),
                        ctl=dec[i, f.data_len: f.data_len + f.ctl_len].tobytes(), crc_stored=int(stored[i]),
                        cell_ticks=float(np.median(cell[a:e])) if e > a else 0.0,
                        phase_rms=float(np.sqrt(np.mean(seg ** 2))) if e > a else 0.0,
                        payload=dec[i].tobytes(), mask=bytes(badmask[i]), crc_kx=self.crcv.kx)
            if e > a:
                runs = np.diff(one_pos[max(a - 1, 0):e])
                blk.err_p99 = float(np.percentile(np.abs(seg), 99))
                blk.violations = int(np.count_nonzero(runs > 3))
                blk.quality = score(blk.err_p99, blk.violations)
            self._parse(blk, fm_like[i])
            out.append(blk)
        return out

    def _parse(self, b: Block, fm_like: bool) -> None:
        c = b.ctl
        if self.fmt.crc_len == 4:                     # QIC-525 family: CB3, CB2, CB1, CB0
            cb3, cb2, cb1, cb0 = c
            b.btype = cb3 & 0x0F
            b.ew = bool(cb3 & 0x80)
            b.track = cb2 >> 4                         # physical track / 2
            b.addr = ((cb2 & 0x0F) << 16) | (cb1 << 8) | cb0
            b.filemark = b.btype == F.BT_FILEMARK
        else:                                          # QIC-24/120/150: B0 track, B1 ctl|num, B2, B3
            b0, b1, b2, b3 = c
            b.track = b0
            b.btype = b1 >> 4
            b.addr = ((b1 & 0x0F) << 16) | (b2 << 8) | b3
            # Filemark data pattern is invalid GCR, so a filemark block shows many GCR "errors";
            # the CRC is computed over the decoded bytes the writing drive used - accept either way.
            # a damaged block's control nibble is garbage: only a CRC-good one may say "filemark" (2026-12-29:
            # damaged blocks with nibble 4 became tapemarks inside SAVSYS 1994 A01)
            b.filemark = bool(fm_like) or (b.btype == F.CN_TD_ECC_FILEMARK and b.crc_ok)
            if fm_like:
                b.notes.append("filemark-pattern")


def decode_stream(bitsobj, fmt: F.Fmt, capture: str = "", decoder: BlockDecoder | None = None) -> List[Block]:
    dec = decoder or BlockDecoder(fmt, capture)
    starts = find_markers(bitsobj.bits)
    return dec.decode(bitsobj.bits, starts, bitsobj.one_pos, bitsobj.one_tick, bitsobj.cell, bitsobj.err)


def decode_payload_at(bits: np.ndarray, start: int, fmt: F.Fmt):
    """Decode one payload starting at code-bit index `start` -> (payload bytes, mask bytes) or None."""
    nb = fmt.payload_bits
    if start + nb > len(bits):
        return None
    by, bad, _ = decode_bits(bits[start:start + nb])
    return by.tobytes(), bytes(bad.astype(np.uint8))


def crc_ok_payload(fmt: F.Fmt, payload: bytes, kx: tuple) -> bool:
    from .crc import crc32_qic, crc16_qic
    n = fmt.data_len + fmt.ctl_len
    stored = int.from_bytes(payload[n:n + fmt.crc_len], "big")
    c0 = crc32_qic(payload[:n], 0) if fmt.crc_len == 4 else crc16_qic(payload[:n], 0)
    return (c0 ^ kx[0] ^ kx[1]) == stored
