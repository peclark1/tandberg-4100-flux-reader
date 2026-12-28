#!/usr/bin/env python3
"""Compare two recovery projects of the same cartridge block by block - e.g. one read on the TDC 4100 and one
on the SLR5. Each project is decoded and merged on its own (no pooling, no rebuilds), then every tape block
number either project has is classed:

  same       CRC-good in both, identical data
  DIFFERENT  CRC-good in both, data differs (should never happen: a CRC false positive or a wrong number)
  only A/B   CRC-good in one project only (the other has it bad, or never read it)
  bad both   present in both, good in neither

    python3 tools/compare_projects.py ~/qic/TRY4 ~/qic/SLR5-TRY1 [--tracks 0,1,2] [--list 20]

Decodes are cached in each project's export/cache, as for the export. Nothing is written to the projects
otherwise.
"""
import argparse
import collections
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicflux.assemble import merge  # noqa: E402
from qicrecover.export import load_blocks  # noqa: E402


def merged(P, label):
    blocks, used, cart, fmt = load_blocks(P, log=lambda *x: None)
    if not blocks:
        sys.exit(f"{label}: nothing decoded in {P}")
    by = merge(blocks, fmt, multipass=True, log=lambda *x: None)
    print(f"{label}: {os.path.basename(os.path.normpath(P))}, {len(used)} passes, {len(by):,} tape blocks, "
          f"{sum(b.crc_ok for b in by.values()):,} good")
    return by


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--tracks", help="only tape blocks whose header names these tracks, e.g. 0,1,2")
    ap.add_argument("--list", type=int, default=20, help="list up to N block numbers per class")
    a = ap.parse_args()
    A, B = merged(a.a, "A"), merged(a.b, "B")
    tracks = {int(t) for t in a.tracks.split(",")} if a.tracks else None

    def track_of(x):
        for by in (A, B):
            if x in by and by[x].crc_ok:
                return by[x].track
        return (A.get(x) or B.get(x)).track

    cls = collections.defaultdict(list)
    per_track = collections.defaultdict(collections.Counter)
    for x in sorted(set(A) | set(B)):
        t = track_of(x)
        if tracks is not None and t not in tracks:
            continue
        ga, gb = x in A and A[x].crc_ok, x in B and B[x].crc_ok
        if ga and gb:
            c = "same" if (A[x].data, A[x].ctl) == (B[x].data, B[x].ctl) else "DIFFERENT"
        elif ga:
            c = "only A good" + ("" if x in B else " (B never read it)")
        elif gb:
            c = "only B good" + ("" if x in A else " (A never read it)")
        else:
            c = "bad in both"
        cls[c].append(x)
        per_track[t][c] += 1
    print()
    for c in sorted(cls, key=lambda k: (k != "same", k)):
        xs = cls[c]
        print(f"{c:28s} {len(xs):8,}" + ("" if c == "same" else
              "   " + " ".join(map(str, xs[:a.list])) + (" ..." if len(xs) > a.list else "")))
    print("\nper track (header track field):")
    for t in sorted(per_track, key=lambda v: (v is None, v)):
        print(f"  track {t}: " + ", ".join(f"{k} {v:,}" for k, v in sorted(per_track[t].items())))
    if cls.get("DIFFERENT"):
        print("\nWARNING: blocks good in both reads with different data - check these before trusting either read")


if __name__ == "__main__":
    main()
