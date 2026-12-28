#!/usr/bin/env python3
"""Try harder to rebuild blocks that never read CRC-good, from every damaged copy of them (no tape motion).

The export's multi-pass repair only searches bytes that the copies flag or dispute, and fixes everything else
to the majority. When that finds nothing, a byte it trusted is wrong too. This tool:

  1. shows every copy of the block: which pass, how many bytes its GCR flagged, and where copies disagree;
  2. ranks every byte by how unsure the copies are about it (flagged values count, at a quarter vote);
  3. widens the search one candidate value at a time, most-unsure byte first, re-checking the CRC at each step.

A CRC-16 cannot tell a right guess from a lucky one beyond a few thousand combinations, so a result is only
accepted when exactly one combination passes and the expected number of false matches (combinations / 65,536)
is at most --max-fp (default 0.05, i.e. at most 3,276 combinations). The header bytes are known (track and block
number) and are fixed. An accepted block goes to PROJECT/export/repairs.json; the next export uses it (checking
its CRC again) and the report names it as an offline repair.

    python3 tools/repair_block.py PROJECT [--also OTHER_PROJECT ...] BLOCK [BLOCK ...]
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.export import load_blocks  # noqa: E402
from qicrecover.repair import crc_hits, repair  # noqa: E402,F401


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("blocks", nargs="+", type=int, help="tape block numbers (as in the export report)")
    ap.add_argument("--also", action="append", default=[], metavar="PROJECT")
    ap.add_argument("--max-fp", type=float, default=0.05)
    a = ap.parse_args()
    log = lambda s: print(s, flush=True)                # noqa: E731
    blocks, used, cart, fmt = load_blocks(a.project, also=a.also, log=lambda s: None)
    meta = json.load(open(os.path.join(a.project, "project.json")))
    base = {int(k): v for k, v in (meta.get("track_base") or {}).items()}
    path = os.path.join(a.project, "export", "repairs.json")
    reps = json.load(open(path)) if os.path.exists(path) else {}
    for addr in a.blocks:
        if any(b.addr == addr and b.crc_ok for b in blocks):
            log(f"block {addr}: already has a CRC-good read - nothing to do")
            continue
        copies = [b for b in blocks if b.addr == addr and not b.crc_ok]
        track = max((t for t, v in base.items() if v < addr), default=0)
        r = repair(addr, copies, fmt, track, a.max_fp, log)
        if r:
            reps[str(addr)] = {"payload": r[0].hex(), "info": r[1]}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(reps, f, indent=1)
    log(f"{len(reps)} repaired block(s) in {path}; run the export again to use them")


if __name__ == "__main__":
    main()
