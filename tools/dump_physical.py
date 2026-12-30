#!/usr/bin/env python3
"""Write every physical tape block of a recovery project, as merged from all its reads, to one binary file:
the complete physical-block image of the cartridge, control blocks included (the .tap export keeps only user
data and filemarks). For analysis and archiving; nothing on the tape or in the project is changed.

    python3 tools/dump_physical.py PROJECT OUT.qpb [--from N] [--to N]

File layout: an ASCII header line "QPB1 <json>\\n" (project, format, block range, sha256 of the captures
list), then one 528-byte record per tape block number from..to, in order:

    0   u32 LE   tape block number
    4   4 bytes  block address as read (track, control nibble | number bits 19..16, number 15..8, 7..0)
    8   u8       flags: 1 = CRC good, 2 = filemark, 4 = no read at all (data zero), 8 = rebuilt, not read
    9   u8       reads of this block number (capped at 255)
    10  u8       CRC-good reads (capped at 255)
    11  u8       reads that saw a filemark (capped at 255)
    12  u8       control nibble of the block used (0xFF if none)
    13  3 bytes  reserved (0)
    16  512      data field of the block used (the CRC-good read, else the best damaged read)
"""
import argparse
import collections
import hashlib
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qicflux.assemble import merge  # noqa: E402
from qicrecover.export import load_blocks  # noqa: E402

REC = 528


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("project")
    ap.add_argument("out")
    ap.add_argument("--from", dest="lo", type=int)
    ap.add_argument("--to", dest="hi", type=int)
    a = ap.parse_args()
    blocks, used, cart, fmt = load_blocks(a.project, log=lambda *x: None)
    n = collections.Counter()
    g = collections.Counter()
    fm = collections.Counter()
    for b in blocks:
        if b.addr is not None and b.addr >= 0:
            n[b.addr] += 1
            g[b.addr] += bool(b.crc_ok)
            fm[b.addr] += bool(b.filemark)
    by = merge(blocks, fmt, multipass=True, log=lambda *x: None)
    lo = a.lo if a.lo is not None else min(by)
    hi = a.hi if a.hi is not None else max(by)
    head = {"project": os.path.basename(os.path.normpath(a.project)), "format": cart.format, "from": lo, "to": hi,
            "record": REC, "passes": used,
            "captures_sha256": hashlib.sha256("\n".join(map(str, used)).encode()).hexdigest()}
    h = hashlib.sha256()
    with open(a.out, "wb") as f:
        line = ("QPB1 " + json.dumps(head) + "\n").encode()
        f.write(line)
        h.update(line)
        for x in range(lo, hi + 1):
            b = by.get(x)
            data = (bytes(b.data) + bytes(512))[:512] if b is not None else bytes(512)
            ctl = (bytes(b.ctl) + bytes(4))[:4] if b is not None and b.ctl is not None else bytes(4)
            flags = 4 if b is None else (1 if b.crc_ok else 0) | (2 if b.filemark else 0) | \
                (8 if b.crc_ok and b.source not in ("flux", "dpll-retry") else 0)
            cn = 0xFF if b is None else (b.btype & 0xFF)
            rec = struct.pack("<I4sBBBBB3x", x, ctl, flags, min(n[x], 255), min(g[x], 255), min(fm[x], 255), cn)
            rec += data
            f.write(rec)
            h.update(rec)
    print(f"wrote {a.out}: blocks {lo}..{hi} ({hi - lo + 1:,} x {REC} bytes), sha256 {h.hexdigest()}")


if __name__ == "__main__":
    main()
