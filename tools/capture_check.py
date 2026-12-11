#!/usr/bin/env python3
"""Quick sanity check of a sigrok binary capture (1 byte/sample): rising edges per second per channel.

    python3 tools/capture_check.py capture.bin [samplerate, default 16e6]

Expected with the drive idle (no tape motion): D2 = pin 7 RCLK ~935 k/s, D0 = pin 5 RPLSTST ~0 k/s.
While reading: D0 ~1.0-1.2 M/s. Millions per second on every channel = floating inputs (analyzer GND not on
drive pin 12)."""
import sys

import numpy as np

f = sys.argv[1]
sr = float(sys.argv[2]) if len(sys.argv) > 2 else 16e6
d = np.memmap(f, dtype=np.uint8, mode="r")
n = len(d)
print(f"{f}: {n / sr:.2f} s at {sr / 1e6:g} MHz")
for ch in range(5):
    row = []
    for t in np.arange(0, n / sr, max(1.0, n / sr / 10)):
        seg = np.asarray(d[int(t * sr):int((t + 0.1) * sr)])
        e = np.count_nonzero(np.diff(((seg >> ch) & 1).astype(np.int8)) == 1)
        row.append(f"{e / 0.1 / 1e3:6.0f}k")
    print(f"D{ch}: " + " ".join(row))
d2 = np.asarray(d[: int(0.1 * sr)])
r = np.count_nonzero(np.diff(((d2 >> 2) & 1).astype(np.int8)) == 1) / 0.1
print("verdict:", "D2 looks like RCLK" if 700e3 < r < 1.4e6 else "D2 is NOT RCLK-like - check analyzer GND and the D2 wire")
