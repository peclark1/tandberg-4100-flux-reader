#!/usr/bin/env python3
"""What kind of block is each block on the tape? Read-only audit of a recovery project's decoded blocks, for
checking the export's structure against the tape itself (2026-12-29, SAVSYS 1994: 512-byte label records with
432 extra bytes, two tapemarks inside QSS1.L2924.A01, QFILEMCD one block short and A01 one block long).

Every QIC-120/150 block carries a control nibble in its block address (formats.CN_*): normal data, filemark,
control, Tandberg vendor-unique ECC / filler / cancel / map blocks. The export writes CN_NORMAL blocks as data,
turns filemarks into tapemarks, lets a CANCEL block remove the tapemark before it, and drops the rest; a block
with no CRC-good read is written as (bad) data whatever it was. This tool shows which of those cases occur.

    python3 tools/block_audit.py PROJECT [--around 1234,5678] [--labels] [--all-special]

Uses the decode cache from Export (export/cache); nothing on the tape or in the project is changed.
"""
import argparse
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qicflux import formats as F  # noqa: E402
from qicflux.assemble import merge  # noqa: E402
from qicrecover.export import LABEL_IDS, load_blocks  # noqa: E402

CN = {v: k[3:] for k, v in vars(F).items() if k.startswith("CN_") and isinstance(v, int)}


def cn(v):
    return CN.get(v, f"nibble {v}")


def ebc(d):
    return d.decode("cp037", "replace").replace("\n", " ")


def kind(b):
    if b is None:
        return "MISSING"
    t = cn(b.btype)
    if b.filemark:
        t += "+FILEMARK"
    return t + ("" if b.crc_ok else " (CRC bad)")


def is_label(b):
    return b is not None and b.crc_ok and b.data[:3].decode("cp037", "replace") in LABEL_IDS


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("project")
    ap.add_argument("--around", default="", help="comma-separated tape block numbers: show 4 blocks either side")
    ap.add_argument("--labels", action="store_true", help="every label block in full, with its extra bytes")
    ap.add_argument("--all-special", action="store_true", help="list every block that is not normal data")
    a = ap.parse_args()

    blocks, used, cart, fmt = load_blocks(a.project, log=lambda *x: None)
    reads = collections.defaultdict(list)
    for b in blocks:
        if b.addr is not None and b.addr >= 0:
            reads[b.addr].append(b)
    by = merge(blocks, fmt, multipass=False, log=lambda *x: None)
    lo, hi = min(by), max(by)
    print(f"{a.project}: {len(used)} passes, tape blocks {lo}..{hi}, {len(blocks):,} reads")

    good = collections.Counter(cn(b.btype) + ("+FM" if b.filemark else "")
                               for b in by.values() if b.crc_ok)
    print("\ncontrol nibble of every block with a CRC-good read:")
    for k, n in good.most_common():
        print(f"  {k:24s} {n:9,}")

    special = [x for x in range(lo, hi + 1) if x in by and by[x].crc_ok and (by[x].btype != F.CN_NORMAL or
                                                                             by[x].filemark)]
    print(f"\nblocks that are not plain data ({len(special)}):")
    for x in special[: None if a.all_special else 60]:
        b = by[x]
        print(f"  {x:7d}  {kind(b):28s} first {b.data[:12].hex()}  last {b.data[-8:].hex()}  '{ebc(b.data[:24])}'")
    if len(special) > 60 and not a.all_special:
        print(f"  ... {len(special) - 60} more (--all-special)")

    bad = [x for x in range(lo, hi + 1) if x not in by or not by[x].crc_ok]
    votes = collections.Counter()
    odd = []
    for x in bad:
        v = collections.Counter(cn(r.btype) for r in reads.get(x, []))
        top = v.most_common(1)[0][0] if v else "MISSING"
        votes[top] += 1
        if top not in ("NORMAL", "MISSING"):
            odd.append((x, dict(v)))
    print(f"\nblocks with no CRC-good read ({len(bad)}), by the control nibble most of their damaged reads show "
          "(written to the .tap as 512 bytes of data):")
    for k, n in votes.most_common():
        print(f"  {k:24s} {n:9,}")
    for x, v in odd[:40]:
        print(f"  {x:7d}  damaged reads say {v}  <- probably not a data block")

    labs = [x for x in range(lo, hi + 1) if is_label(by.get(x))]
    print(f"\nlabel blocks ({len(labs)}): bytes 80..511 - how many are non-zero, and whether they repeat the "
          "same bytes of the block written before it (a drive or host buffer not cleared)")
    for x in labs if a.labels else labs[:12]:
        d = by[x].data
        tail = d[80:]
        prev = next((by[y].data for y in range(x - 1, max(lo, x - 50) - 1, -1) if y in by and by[y].crc_ok
                     and not by[y].filemark and by[y].btype == F.CN_NORMAL), None)
        same = sum(1 for i, c in enumerate(tail) if prev is not None and prev[80 + i] == c) if prev else 0
        print(f"  {x:7d}  {kind(by[x]):12s} '{ebc(d[:80]).rstrip()}'")
        print(f"           extra: {sum(1 for c in tail if c):3d}/432 non-zero, {same:3d}/432 equal to the previous "
              f"data block; 80..111 {tail[:32].hex()}  last 16 {d[-16:].hex()}")
    if len(labs) > 12 and not a.labels:
        print(f"  ... {len(labs) - 12} more (--labels)")

    for s in [int(v) for v in a.around.split(",") if v.strip()]:
        print(f"\naround block {s}:")
        for x in range(s - 4, s + 5):
            b = by.get(x)
            n = len(reads.get(x, []))
            ng = sum(r.crc_ok for r in reads.get(x, []))
            fm = sum(r.filemark for r in reads.get(x, []))
            d = b.data if b is not None else b""
            print(f"  {'>' if x == s else ' '}{x:7d}  {kind(b):28s} reads {n:2d} good {ng:2d} filemark {fm:2d}  "
                  f"{d[:12].hex():24s} '{ebc(d[:20])}'")


if __name__ == "__main__":
    main()
