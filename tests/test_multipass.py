"""Multi-pass vote + CRC-guided repair on a block that never reads CRC-good."""
import os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from qicflux import formats as F
from types import SimpleNamespace as Block
from qicflux.crc import crc16_qic, crc32_qic
from qicflux.assemble import multipass_repair


def make(fmt, rnd):
    n = fmt.data_len + fmt.ctl_len
    msg = bytes(rnd.randrange(256) for _ in range(n))
    if fmt.crc_len == 4:
        c, kx = crc32_qic(msg), (crc32_qic(bytes(n)) ^ crc32_qic(bytes(n), 0), 0)
    else:
        c, kx = crc16_qic(msg), (crc16_qic(bytes(n)) ^ crc16_qic(bytes(n), 0), 0)
    return msg + c.to_bytes(fmt.crc_len, "big"), kx


def run(fmt, seed):
    rnd = random.Random(seed)
    good, kx = make(fmt, rnd)
    L = len(good)
    hard = rnd.randrange(L)            # every pass reads this byte differently
    passes = []
    for p in range(5):
        b = bytearray(good)
        b[hard] ^= 1 + p
        for _ in range(2):            # independent errors seen by one pass only
            j = rnd.randrange(L)
            b[j] ^= rnd.randrange(1, 256)
        passes.append(Block(addr=7, crc_ok=False, payload=bytes(b), mask=bytes(L), crc_kx=kx, alt=[]))
    out = multipass_repair(fmt, {7: passes}, log=lambda *a: None)
    assert 7 in out and out[7][0] == good, (fmt.name, seed)
    # with two passes and the same damage there is not enough information: must refuse, not guess
    out2 = multipass_repair(fmt, {7: passes[:1]}, log=lambda *a: None)
    assert 7 not in out2 or out2[7][0] == good


if __name__ == "__main__":
    for fmt in (F.QIC150, F.QIC525):
        for s in range(5):
            run(fmt, s)
        print(f"{fmt.name} multipass repair: OK")
