"""0,2 GCR 4b/5b code used by QIC-24/120/150/525/1000 (Reference Manual Table 6.1 / 6.2).

A byte B7..B0 is split into nibble 2 (B7..B4) -> code bits E9..E5 and nibble 1 (B3..B0) -> E4..E0.
E9 is recorded first.  Each '1' code bit is a flux reversal (NRZI).
"""
import numpy as np

ENC = [0b11001, 0b11011, 0b10010, 0b10011, 0b11101, 0b10101, 0b10110, 0b10111,
       0b11010, 0b01001, 0b01010, 0b01011, 0b11110, 0b01101, 0b01110, 0b01111]

MARKER = (0b11111, 0b00111)       # block marker E9..E5, E4..E0
FILEMARK_SYM = 0b00101            # QIC-24/120/150 filemark data pattern: 00101 00101 per byte
INVALID = 0xFF

# 5-bit symbol -> nibble (or INVALID)
DEC = np.full(32, INVALID, dtype=np.uint8)
for nib, sym in enumerate(ENC):
    DEC[sym] = nib

MARKER_BITS = np.array([1, 1, 1, 1, 1, 0, 0, 1, 1, 1], dtype=np.uint8)


def encode_bytes(data: bytes) -> np.ndarray:
    """bytes -> code bits (uint8 0/1), E9 first."""
    a = np.frombuffer(bytes(data), dtype=np.uint8)
    hi = np.array(ENC, dtype=np.uint16)[a >> 4]
    lo = np.array(ENC, dtype=np.uint16)[a & 15]
    words = (hi << 5) | lo                          # 10-bit
    shifts = np.arange(9, -1, -1, dtype=np.uint16)
    return ((words[:, None] >> shifts) & 1).astype(np.uint8).ravel()


def decode_bits(bits: np.ndarray):
    """code bits (len multiple of 10) -> (bytes ndarray, invalid-mask ndarray, raw 10-bit words)."""
    n = len(bits) // 10
    b = bits[: n * 10].reshape(n, 10).astype(np.uint16)
    w = np.zeros(n, dtype=np.uint16)
    for i in range(10):
        w = (w << 1) | b[:, i]
    hi = DEC[w >> 5]
    lo = DEC[w & 31]
    bad = (hi == INVALID) | (lo == INVALID)
    out = ((hi.astype(np.uint16) & 15) << 4 | (lo & 15)).astype(np.uint8)
    return out, bad, w
