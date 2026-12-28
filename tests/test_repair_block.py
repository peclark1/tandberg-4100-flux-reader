"""tools/repair_block.py: a byte the majority of copies misread is recovered from a flagged minority value."""
import importlib.util
import os
from types import SimpleNamespace

import numpy as np

from qicflux import formats as F
from qicflux.crc import crc16_qic

spec = importlib.util.spec_from_file_location(
    "repair_block", os.path.join(os.path.dirname(__file__), "..", "tools", "repair_block.py"))
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)


def test_minority_value_found_and_header_fixed():
    fmt = F.QIC120
    rng = np.random.default_rng(3)
    addr, track = 19644, 1
    data = rng.integers(0, 256, fmt.data_len, dtype=np.uint8).tobytes()
    ctl = bytes([track, (addr >> 16) & 0x0F, (addr >> 8) & 0xFF, addr & 0xFF])
    msg = data + ctl
    good = msg + crc16_qic(msg, 0).to_bytes(2, "big")
    L = len(good)

    def copy(changes, flagged):
        p = bytearray(good)
        for j, v in changes.items():
            p[j] = v
        m = bytearray(L)
        for j in flagged:
            m[j] = 1
        return SimpleNamespace(payload=bytes(p), mask=bytes(m), alt=[], notes=["pass x"], source="flux",
                               crc_kx=(0, 0))
    wrong = good[10] ^ 0x5A
    copies = [copy({10: wrong, 300: 0x00, fmt.data_len + 2: 0x99}, []),     # header byte junk too
              copy({10: wrong}, [200]),
              copy({200: good[200] ^ 1}, [10, 200])]                          # right value at 10, flagged
    r = rb.repair(addr, copies, fmt, track, 0.05, lambda s: None)
    assert r is not None and r[0] == good
