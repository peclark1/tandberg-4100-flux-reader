#!/usr/bin/env python3
"""Watch the drive's position counter and status bytes while the tape moves - with the capture running.

Question (2026-12-14): the app ended a whole-track pass after ~0.5 s of data, deciding the counter had
stood still. Does $3563 change during motion, how fast do service-port peeks answer while the tape moves,
and which RAM bytes tell "moving / stopped at an end"?

    python3 tools/counter_watch.py PORT OUTDIR [--seconds 6]

Primes (rewind, one SCSI block, rewind), then: forward for SECONDS, rest 20 s, reverse until the counter is
back where it started (or 2*SECONDS). Every poll prints time, peek latency, the counter and status bytes.
The analyzer records both motions (OUTDIR/cw_fwd.bin, cw_rev.bin). The tape is stopped on any error.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.drive import FORWARD, REVERSE  # noqa: E402
from qicrecover.real import RealDrive  # noqa: E402


def watch(a):
    w = {"$007D": 0x007D, "head flags": a["flags_head"], "adj flags": a["flags_adj"], "spd": a["speed_now"]}
    if a["pos"] == 0x3563:                  # 07:08 only: $2016 tape zone
        w = {"$2016 zone": 0x2016, **w}
    return w


def poll(d):
    t = time.time()
    raw = d._peek32(d.a["pos"])
    t1 = time.time()
    st = {k: d.p.peek(a) for k, a in watch(d.a).items()}
    t2 = time.time()
    return raw, (t1 - t) * 1000, (t2 - t1) * 1000, st


def run(d, direction, seconds, out, stop_at=None):
    path = os.path.join(out, f"cw_{'fwd' if direction == FORWARD else 'rev'}.bin")
    d.start_capture(path)
    rows = []
    try:
        print(f"\n== {direction}  (t, counter peek ms, status peeks ms, counter, delta, status)")
        raw0, *_ = poll(d)
        t0 = time.time()
        d.move(direction)
        tm = time.time()
        print(f"   move command answered after {(tm - t0) * 1000:.0f} ms")
        last = raw0
        while True:
            raw, ms_c, ms_s, st = poll(d)
            t = time.time() - t0
            rows.append((t, raw))
            print(f"   {t:6.2f}s  {ms_c:5.0f} {ms_s:5.0f}  {raw:10d} {raw - last:+7d}  "
                  + " ".join(f"{k}={v:02x}" for k, v in st.items()))
            last = raw
            if t > seconds:
                break
            if stop_at is not None and t > 2 and raw <= stop_at:
                break
            time.sleep(0.2)
    finally:
        d.stop()
        time.sleep(0.5)
        d.stop_capture()
    raw, ms_c, ms_s, st = poll(d)
    print(f"   stopped: counter {raw}, " + " ".join(f"{k}={v:02x}" for k, v in st.items()))
    print(f"   capture {path}: {os.path.getsize(path) / 1e6:.0f} MB"
          + (f"; serial errors recovered so far: {d.p.recovered}" if getattr(d.p, "recovered", 0) else ""))
    return raw0, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("outdir")
    ap.add_argument("--seconds", type=float, default=6)
    ap.add_argument("--tape", default="/dev/nst0")
    a = ap.parse_args()
    os.makedirs(a.outdir, exist_ok=True)
    d = RealDrive(port=a.port, tape=a.tape)
    d.open()
    try:
        print("== prime (rewind, one-block read, rewind)")
        d.prime()
        print(f"   counter at BOT: {d._peek32(d.a["pos"])}")
        start, rows = run(d, FORWARD, a.seconds, a.outdir)
        changes = sum(1 for (_, x), (_, y) in zip(rows, rows[1:]) if x != y)
        print(f"   counter changed between {changes} of {len(rows) - 1} polls")
        print("== rest 20 s")
        time.sleep(20)
        run(d, REVERSE, 2 * a.seconds, a.outdir, stop_at=start)
    finally:
        d.stop()
        d.stop_capture()


if __name__ == "__main__":
    main()
