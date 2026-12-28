#!/usr/bin/env python3
"""Decode the captures of an offset sweep (scripts/offset_sweep.sh) and compare timing quality per head offset.

    python3 tools/offset_quality.py SWEEPDIR [--rate 16e6] [--blocks 300-1600] [--watch 230,231]

For each capture: median and spread of the per-block timing-quality score over the good blocks in --blocks
(qicflux/quality.py), the number of blocks read and failed, and the state of the --watch blocks (e.g. the
damaged 230/231). Writes SWEEPDIR/quality.json and per-capture .blocks.jsonl next to each capture.
"""
import argparse
import glob
import json
import os
import re
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicflux import formats as F                       # noqa: E402
from qicflux.fluxio import open_flux                    # noqa: E402
from qicflux.pipeline import decode_capture             # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sweepdir")
    ap.add_argument("--rate", type=float, default=16e6)
    ap.add_argument("--blocks", default="300-1600", help="address range of good tape to score")
    ap.add_argument("--watch", default="230,231", help="blocks to report individually")
    ap.add_argument("--format", default="qic120", help="decoder format (qic120 / qic150 share the block format)")
    a = ap.parse_args()
    lo, hi = (int(x) for x in a.blocks.split("-"))
    watch = [int(x) for x in a.watch.split(",") if x]
    fmt = F.get(a.format)
    rows = []
    for path in sorted(glob.glob(os.path.join(a.sweepdir, "pass*_off*.bin"))):
        m = re.search(r"pass(\d+)(?:_s\d+)?_off_?([pm+-]?)(\d+)\.bin$", path)
        if not m:
            continue
        pas, off = int(m.group(1)), int(m.group(3)) * (-1 if m.group(2) in ("m", "-") else 1)
        print(f"decoding {os.path.basename(path)} ...", flush=True)
        blks = decode_capture(open_flux(path, samplerate=a.rate, channel=0, edges="rising"), fmt, capture=path,
                              log=lambda *x: None)
        with open(path[:-4] + ".blocks.jsonl", "w") as f:
            for b in blks:
                f.write(json.dumps({"addr": b.addr, "ok": b.crc_ok, "src": b.source, "q": b.quality,
                                    "p99": round(b.err_p99, 4), "viol": b.violations, "t": b.start_tick}) + "\n")
        good = [b for b in blks if b.crc_ok and lo <= b.addr <= hi]
        qs = sorted(b.quality for b in good)
        best = {}
        for b in blks:
            if b.addr in watch:
                cur = best.get(b.addr)
                if cur is None or (b.crc_ok and not cur.crc_ok) or (b.crc_ok == cur.crc_ok and b.quality > cur.quality):
                    best[b.addr] = b
        row = {"pass": pas, "file": os.path.basename(path), "offset": off, "blocks": len(blks), "bad": sum(not b.crc_ok for b in blks),
               "scored": len(qs), "median": statistics.median(qs) if qs else None,
               "p10": qs[len(qs) // 10] if qs else None, "p90": qs[9 * len(qs) // 10] if qs else None,
               "missing_pulses": sum(b.violations for b in good),
               "watch": {w: ({"ok": best[w].crc_ok, "q": best[w].quality, "viol": best[w].violations}
                             if w in best else None) for w in watch}}
        rows.append(row)
    json.dump(rows, open(os.path.join(a.sweepdir, "quality.json"), "w"), indent=1)
    print(f"\n{'pass':>4} {'offset':>6} {'blocks':>6} {'bad':>4} {'scored':>6} {'median q':>8} {'p10':>6} {'p90':>6}"
          f" {'miss':>5}  watch")
    for r in rows:
        w = "  ".join(f"{k}:" + ("--" if v is None else ("ok" if v["ok"] else f"BAD({v['viol']} miss)"))
                      for k, v in r["watch"].items())
        med = f"{r['median']:.1f}" if r["median"] is not None else "-"
        print(f"{r['pass']:>4} {r['offset']:>+6d} {r['blocks']:>6} {r['bad']:>4} {r['scored']:>6} {med:>8} "
              f"{(r['p10'] or 0):>6.1f} {(r['p90'] or 0):>6.1f} {r['missing_pulses']:>5}  {w}  {r['file']}")
    by = {}
    for r in rows:
        if r["median"] is not None:
            by.setdefault(r["offset"], []).append(r["median"])
    if by:
        print("\nmedian quality by offset: " + "  ".join(f"{o:+d}: {statistics.mean(v):.1f}" for o, v in sorted(by.items())))


if __name__ == "__main__":
    main()
