"""Synthetic QIC track generator - used to test the decoder end-to-end without a drive.

Produces the code bitstream a drive would write, then flux transition times with tape-speed
wander, instantaneous speed variation and timing jitter, optionally damaged, and writes them as a
sigrok-style binary sample file (what an FX2LP logic analyser would record) or as QFX.
"""
from __future__ import annotations

import struct
from typing import List, Tuple

import numpy as np

from . import formats as F
from .crc import crc32_qic, crc16_qic
from .ecc import EccParams, erasure_fill
from .gcr import encode_bytes, MARKER_BITS, FILEMARK_SYM
from .fluxio import write_qfx_header, PKT_SYNC, PKT_FLUX

SYNTH_ECC = EccParams(poly=0x11D, b=1, reverse=True, cover_cb3=True, phase=0)


def ones(n):
    return np.ones(n, dtype=np.uint8)


# ------------------------------------------------------------------ QIC-525
def physical_525(items: List[Tuple[str, bytes]], variable: bool) -> List[Tuple[int, bytes]]:
    """items: ('rec', bytes) | ('fm', b'').  Returns [(btype, 1024-byte data)] without ECC blocks."""
    out = [(F.BT_IDENT, b"QIC-525 SYNTHETIC qicflux test".ljust(1024, b"\0"))]
    fixed = bytearray()
    for kind, data in items:
        if kind == "fm":
            if fixed:
                out.append((F.BT_FULL_QIC02, bytes(fixed).ljust(1024, b"\0")))
                fixed.clear()
            out.append((F.BT_FILEMARK, bytes(1024)))
            continue
        if not variable:
            fixed += data
            while len(fixed) >= 1024:
                out.append((F.BT_FULL_QIC02, bytes(fixed[:1024])))
                del fixed[:1024]
            continue
        for i in range(0, len(data), 1024):
            chunk = data[i:i + 1024]
            last = i + 1024 >= len(data)
            if len(chunk) == 1024:
                out.append((F.BT_FULL_END if last else F.BT_FULL_PARTIAL, chunk))
            else:
                n = len(chunk)
                t = F.BT_VAR_0 + (n >> 8)
                d = bytearray(chunk.ljust(1024, b"\0"))
                d[1023] = n & 0xFF            # synthetic convention == decoder's 'last' hypothesis
                out.append((t, bytes(d)))
    if fixed:
        out.append((F.BT_FULL_QIC02, bytes(fixed).ljust(1024, b"\0")))
    return out


def framed_525(phys: List[Tuple[int, bytes]], track: int = 0, p: EccParams = SYNTH_ECC):
    """Insert 2 ECC blocks after every 14 blocks, pad last frame with fillers.  Returns [(addr, cb3, data)]."""
    phys = list(phys)
    while len(phys) % 14:
        phys.append((F.BT_FILLER, bytes(1024)))
    out = []
    addr = 0
    for f0 in range(0, len(phys), 14):
        frame = phys[f0:f0 + 14]
        mat = np.zeros((16, 1025), dtype=np.uint8)
        for k, (t, d) in enumerate(frame):
            mat[k, :1024] = np.frombuffer(d, np.uint8)
            mat[k, 1024] = t
        filled = erasure_fill(mat, [14, 15], p)
        for k in range(16):
            out.append((addr, int(filled[k, 1024]), filled[k, :1024].tobytes()))
            addr += 1
    return out


def bits_525(blocks, track: int = 0, long_pre: int = 3000, pre: int = 450, post: int = 12) -> np.ndarray:
    parts = [ones(long_pre)]
    for addr, cb3, data in blocks:
        ctl = bytes([cb3, ((track // 2) << 4) | ((addr >> 16) & 0xF), (addr >> 8) & 0xFF, addr & 0xFF])
        crc = crc32_qic(data + ctl)
        payload = data + ctl + struct.pack(">I", crc)
        parts += [ones(pre - 5), MARKER_BITS, encode_bytes(payload), ones(post)]
    parts.append(ones(9000))   # elongated postamble
    return np.concatenate(parts)


# ------------------------------------------------------------------ QIC-150
def bits_150(items: List[Tuple[str, bytes]], track: int = 0, pre: int = 200, post: int = 8,
             start: int = 1) -> np.ndarray:
    parts = [ones(16000)]
    num = start
    buf = bytearray()
    blocks = []
    for kind, data in items:
        if kind == "fm":
            while buf:
                blocks.append(("d", bytes(buf[:512]).ljust(512, b"\0")))
                del buf[:512]
            blocks.append(("fm", b""))
        else:
            buf += data
    while buf:
        blocks.append(("d", bytes(buf[:512]).ljust(512, b"\0")))
        del buf[:512]
    for kind, data in blocks:
        addr = bytes([track, (num >> 16) & 0xF, (num >> 8) & 0xFF, num & 0xFF])
        if kind == "fm":
            w = (FILEMARK_SYM << 5) | FILEMARK_SYM
            fm = np.array([(w >> s) & 1 for s in range(9, -1, -1)], dtype=np.uint8)
            dbits = np.tile(fm, 512)
            crc = crc16_qic(bytes(512) + addr)
            tail = encode_bytes(addr + struct.pack(">H", crc))
            parts += [ones(5500), MARKER_BITS, dbits, tail, ones(post)]
        else:
            crc = crc16_qic(data + addr)
            parts += [ones(pre - 5), MARKER_BITS, encode_bytes(data + addr + struct.pack(">H", crc)), ones(post)]
        num += 1
    parts.append(ones(6000))
    return np.concatenate(parts)


# ------------------------------------------------------------------ flux
def bits_to_flux(bits: np.ndarray, cell_s: float, rng: np.random.Generator, wander=0.02, wander_hz=13.0,
                 isv=0.015, jitter=0.04) -> np.ndarray:
    """Return transition times (s). '1' bits are transitions; timing perturbed like a real tape."""
    n = len(bits)
    tnom = np.arange(n) * cell_s
    speed = 1 + wander * np.sin(2 * np.pi * wander_hz * tnom)
    # ISV: low-pass filtered noise on ~100-bit scale
    noise = rng.standard_normal(n // 64 + 2)
    isvv = np.interp(np.arange(n) / 64, np.arange(len(noise)), noise) * isv
    cell = cell_s / (speed + isvv)
    edges = np.cumsum(cell)
    t = edges[bits.astype(bool)]
    t = t + rng.standard_normal(len(t)) * jitter * cell_s
    return np.sort(t)


def damage(t: np.ndarray, t0: float, dur: float, rng, mode="dropout") -> np.ndarray:
    m = (t >= t0) & (t < t0 + dur)
    if mode == "dropout":
        return t[~m]
    keep = t[~m]
    noise = rng.uniform(t0, t0 + dur, size=int(m.sum() * 0.6))
    return np.sort(np.concatenate((keep, noise)))


def write_sigrok(path: str, t: np.ndarray, samplerate: float, extra_s: float = 1e-3) -> None:
    """NRZ level toggling at each transition, 1 byte per sample, channel 0 - like fx2lafw -O binary."""
    idx = np.rint(t * samplerate).astype(np.int64)
    n = int(idx[-1] + extra_s * samplerate)
    lvl = np.zeros(n + 1, dtype=np.int8)
    np.add.at(lvl, idx, 1)
    s = (np.cumsum(lvl) & 1).astype(np.uint8)
    s.tofile(path)


def write_qfx(path: str, t: np.ndarray, tick_hz: float = 150e6) -> None:
    ticks = np.rint(t * tick_hz).astype(np.int64)
    d = np.diff(np.concatenate(([0], ticks)))
    with open(path, "wb") as f:
        write_qfx_header(f, {"tick_hz": tick_hz, "device": "synthetic", "channels": {"0": "FLUX"}})
        words = []
        for v in d:
            if 0 < v < 65536:
                words.append(int(v))
            else:
                words += [0, int(v) & 0xFFFF, int(v) >> 16]
        w = np.array(words, dtype="<u2").tobytes()
        for i in range(0, len(w), 4096):
            pl = w[i:i + 4096]
            f.write(bytes([PKT_SYNC, PKT_FLUX]) + struct.pack("<H", len(pl)) + pl)
