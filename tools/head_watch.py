#!/usr/bin/env python3
"""Read-only watch of the head and direction state while the DRIVE reads by itself (over SCSI).

Question (2026-12-28, SLR5): reverse tracks decode badly when the app positions the head through the service
port, forward tracks well. Where does the drive put the head, and with which flags, when it reads a reverse
track itself? Prints one line per change: time, current track, stepper now/target, head offset, flags,
$007D (b4 = direction) and the speed index. Peeks only.

    python3 tools/head_watch.py /dev/ttyUSB0 --seconds 300 > watch.txt
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import svcport  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dev")
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--interval", type=float, default=0.2)
    a = ap.parse_args()
    p = svcport.Port(a.dev, 19200, 0.5, False)
    if p.unlock()[:1] != b"\x00":
        sys.exit("service port did not unlock")
    pr = p.prof
    print(f"# {pr['name']}", flush=True)
    t0, last = time.time(), None
    while time.time() - t0 < a.seconds:
        try:
            row = (p.peek(pr["track"]), p.peek16(pr["stepper"]), p.peek16(pr["stepper_target"]),
                   svcport.s16(p.peek16(pr["head_offset"])), p.peek(pr["flags_adj"]), p.peek(pr["flags_remap"]),
                   p.peek(pr["flags_head"]), p.peek(0x007D), p.peek(pr["speed_now"]))
        except IOError as e:
            print(f"{time.time() - t0:7.1f}  peek failed: {e}", flush=True)
            time.sleep(1)
            continue
        if row != last:
            tr, st, tg, off, fa, fr, fh, d, sp = row
            print(f"{time.time() - t0:7.1f}  track {tr:2d}  stepper {st:5d} target {tg:5d}  offset {off:+5d}  "
                  f"adj {fa:02X} remap {fr:02X} head {fh:02X}  7D {d:02X}  speed {sp}", flush=True)
            last = row
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
