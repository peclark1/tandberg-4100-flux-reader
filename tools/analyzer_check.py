#!/usr/bin/env python3
"""Check the analyzer hookup after (re)connecting it - one second of capture, tape stopped, nothing moves.

Wiring (docs/FIRST_CAPTURE.md): D0 yellow -> pin 5, D1 green -> 6, D2 blue -> 7, D3 purple -> 8,
D4 white -> 10, GND -> 12. With the drive powered, a cartridge in and the tape stopped, the pins idle as
recorded on 2026-12-10: 5 and 8 low, 6 and 10 high, 7 (RCLK) a free-running clock near 935 kHz.

    python3 tools/analyzer_check.py            # needs sigrok-cli and numpy

A wire on the wrong pin or a loose ground shows up as a channel that does not match. The real proof is still a
decoded pass (scripts/service_motion_capture.sh OUT 8 forward, then decode): ~1,690 blocks in 8 s on track 0
of the QIC-120 scratch tape.
"""
import os
import subprocess
import sys
import tempfile

import numpy as np

RATE = 16_000_000
EXPECT = [  # channel, wire, pin, what idle looks like, check(high fraction, edges per second)
    ("D0", "yellow", 5, "low (flux pulses only while the tape moves)", lambda h, e: h < 0.05),
    ("D1", "green", 6, "steady high", lambda h, e: h > 0.95 and e < 1000),
    ("D2", "blue", 7, "RCLK, free-running clock ~935 kHz", lambda h, e: 0.2 < h < 0.8 and 1.0e6 < e < 3.0e6),
    ("D3", "purple", 8, "low", lambda h, e: h < 0.05),
    ("D4", "white", 10, "high", lambda h, e: h > 0.95 and e < 1000),
]


def main():
    path = os.path.join(tempfile.mkdtemp(), "check.bin")
    cmd = ["sigrok-cli", "-d", "fx2lafw", "--config", f"samplerate={RATE // 1_000_000}m",
           "--channels", "D0,D1,D2,D3,D4", "--samples", str(RATE), "-O", "binary", "-o", path]
    # stdin kept open: with /dev/null, sigrok-cli --continuous quits at once (2026-12-14)
    r = subprocess.run(cmd, stdin=subprocess.PIPE, capture_output=True, text=True, timeout=30)
    if r.returncode or not os.path.exists(path):
        sys.exit(f"sigrok-cli failed (exit {r.returncode}): {r.stderr.strip() or 'no output'} - is the analyzer "
                 "plugged in? `sigrok-cli --scan` should list fx2lafw")
    data = np.fromfile(path, dtype=np.uint8)
    os.remove(path)
    secs = len(data) / RATE
    print(f"captured {len(data):,} samples ({secs:.2f} s at 16 MHz)\n")
    bad = 0
    for bit, (ch, wire, pin, what, ok) in enumerate(EXPECT):
        b = (data >> bit) & 1
        high = float(b.mean())
        edges = int(np.count_nonzero(np.diff(b))) / secs
        good = ok(high, edges)
        bad += not good
        print(f"  {ch} {wire:<6} pin {pin:<2}  high {high * 100:5.1f} %  {edges / 1e3:8.1f} k edges/s   "
              f"{'OK  ' if good else 'CHECK'}  expected: {what}")
    rclk = int(np.count_nonzero(np.diff((data >> 2) & 1))) / secs / 2
    if bad and 3.0e6 < rclk < 6.0e6:
        print(f"\nRCLK (pin 7) runs at {rclk / 1e6:.1f} MHz: the drive is still starting up or loading, or its read "
              "channel is not yet set for this cartridge (seen 2026-12-27 right after power-up; normal again two "
              "minutes later). Wait a minute and run this again, or prime the drive. The wiring is probably fine.")
    else:
        print("\nall channels match the recorded idle pattern" if not bad else
              f"\n{bad} channel(s) do not match: check that wire's pin, and the ground on pin 12. (Drive powered, "
              "cartridge in, tape stopped?)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
