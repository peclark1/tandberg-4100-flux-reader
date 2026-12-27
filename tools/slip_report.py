#!/usr/bin/env python3
"""Look at what the position counter did, block by block, in a project's passes (reads the project only).

A tape-slip stop compares the counter with where blocks should be. Two things can look alike:
  - rewritten blocks: a sudden step at one place, already present in the survey -> not slip
  - real slip: the counter drifts gradually against the blocks, and the survey did not have it

    python3 tools/slip_report.py ~/qic-projects/scratch-test3 [--track 0] [--passes 4]

For the survey and the last few passes on the track it prints the counter minus the nominal block position,
in steps along the pass, and for re-read passes also the counter minus where the survey saw each block.
"""
import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.drive import Cartridge  # noqa: E402


def med(v):
    v = sorted(v)
    return v[len(v) // 2] if v else float("nan")


def show(title, rows, ref, step=12):
    """rows: [(addr, counter)] in read order; ref(addr) -> reference position or None."""
    pts = [(a, c - ref(a)) for a, c in rows if ref(a) is not None]
    if len(pts) < 5:
        print(f"  {title}: too few blocks with a reference ({len(pts)})")
        return
    print(f"  {title}: {len(pts)} blocks, addr {pts[0][0]}..{pts[-1][0]}")
    n = max(1, len(pts) // step)
    for i in range(0, len(pts), n):
        chunk = pts[i:i + n]
        print(f"     addr {chunk[0][0]:>6}..{chunk[-1][0]:<6}  residual {med([r for _, r in chunk]):8.1f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--track", type=int, default=0)
    ap.add_argument("--passes", type=int, default=4, help="how many of the latest passes on the track")
    a = ap.parse_args()
    meta = json.load(open(os.path.join(a.project, "project.json")))
    cart = Cartridge(**meta["cartridge"])
    db = sqlite3.connect(os.path.join(a.project, "blocks.sqlite"))
    cols = [r[1] for r in db.execute("pragma table_info(readings)")]
    ctr = "coalesce(r.counter, r.pos)" if "counter" in cols else "r.pos"
    passes = db.execute("select id, kind, direction, note from passes where track = ? order by id", (a.track,)).fetchall()
    survey_ids = [p[0] for p in passes if p[1] == "survey"]
    seen = {}
    for sid in survey_ids:
        for addr, c in db.execute(f"select r.addr, {ctr} from readings r where r.pass_id = ? and r.ok = 1 "
                                  f"and {ctr} is not null order by r.rowid", (sid,)):
            seen.setdefault(addr, c)
    nominal = lambda addr: cart.block_position(a.track, addr)
    print(f"track {a.track}: {len(passes)} passes, survey pass(es) {survey_ids}, {len(seen)} blocks with a survey "
          f"position\n")

    def rows_of(pid):
        return db.execute(f"select r.addr, {ctr} from readings r where r.pass_id = ? and r.ok = 1 and "
                          f"{ctr} is not null order by r.rowid", (pid,)).fetchall()

    regions = meta.get("regions", [])
    for r in regions:
        if r["track"] == a.track:
            print(f"region {r['id']}: blocks {min(r['addrs'])}..{max(r['addrs'])}, {r.get('passes', 0)} re-read passes")
    print()
    for sid in survey_ids:
        rows = rows_of(sid)
        lo = min((min(r["addrs"]) for r in regions if r["track"] == a.track), default=None)
        if lo is not None:                        # just the stretch around the damaged region
            rows = [x for x in rows if lo - 150 <= x[0] <= lo + 250]
        print(f"survey pass {sid}, around the damaged region:")
        show("counter - nominal", rows, nominal)
        print()
    for pid, kind, direction, note in passes[-a.passes:]:
        if kind == "survey":
            continue
        rows = rows_of(pid)
        print(f"pass {pid} ({kind}, {direction}) {note or ''}")
        show("counter - nominal", rows, nominal)
        show("counter - survey position", rows, lambda addr: seen.get(addr))
        print()


if __name__ == "__main__":
    main()
