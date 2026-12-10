"""CRCs used by the QIC formats.

QIC-525/1000/2GB/4GB: G(x) = x^32 + x^28 + x^26 + x^19 + x^17 + x^10 + x^6 + x^2 + 1  (0x140A0445)
QIC-24/120/150:       G(x) = x^16 + x^12 + x^5 + 1                                       (0x1021)
Both: register preset to all ones, MSB-first over data field then control/address bytes,
CRC recorded MSB first.  The manual does not mention a final inversion; the decoder still
auto-detects a small set of variants (see blocks.CrcVariant) in case a drive deviates.
"""
import numpy as np


def _table(poly: int, width: int):
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    t = np.zeros(256, dtype=np.uint64)
    for i in range(256):
        c = i << (width - 8)
        for _ in range(8):
            c = ((c << 1) ^ poly) & mask if c & top else (c << 1) & mask
        t[i] = c
    return [int(x) for x in t]


_T32 = _table(0x140A0445, 32)
_T16 = _table(0x1021, 16)


def crc32_qic(data: bytes, init: int = 0xFFFFFFFF) -> int:
    c = init
    t = _T32
    for b in data:
        c = ((c << 8) & 0xFFFFFFFF) ^ t[((c >> 24) ^ b) & 0xFF]
    return c


def crc16_qic(data: bytes, init: int = 0xFFFF) -> int:
    c = init
    t = _T16
    for b in data:
        c = ((c << 8) & 0xFFFF) ^ t[((c >> 8) ^ b) & 0xFF]
    return c
