#!/usr/bin/env python3
"""Watch a TDC 4100-family drive in BOOTUP* recovery state (rear pin 6 grounded at power-up) on the service port.

Read-only: it sends only the unlock sequence ($8E + key), which reads and writes nothing in the drive.

    python3 tools/recovery_probe.py /dev/ttyUSB0          # start it, THEN switch the drive on
    python3 tools/recovery_probe.py /dev/ttyUSB0 peek     # phase 2 reads bank 0 $FFFE/$FFFF (the reset vector)
                                                          # every 0.25 s instead of only listening

Phase 1: from the moment it starts, sends the unlock every 0.5 s until the drive answers (or 20 s pass), so the
earliest moment the drive listens is found. Phase 2: sends nothing for 15 s and prints every byte the drive
sends, with its time, to see what the drive does after it answered (reset loop, status bytes, silence).
"""
import sys
import time

import serial

KEY = bytes([0x8E, 0x55, 0x00, 0xAA, 0xFF, 0x5F, 0xA0, 0x93, 0x6C])


def main():
    dev = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyUSB0"
    s = serial.Serial(dev, 19200, timeout=0.05)
    time.sleep(0.2)
    s.reset_input_buffer()
    t0 = time.time()
    print("phase 1: sending the unlock every 0.5 s - switch the drive on now", flush=True)
    answered = None
    while time.time() - t0 < 20:
        s.write(KEY)
        t_sent = time.time() - t0
        r = b""
        end = time.time() + 0.45
        while time.time() < end:
            r += s.read(16)
        if r:
            print(f"  {t_sent:6.2f} s  unlock -> {r.hex(' ')}", flush=True)
            answered = t_sent
            break
    if answered is None:
        print("  no answer in 20 s")
    if answered is not None and len(sys.argv) > 2 and sys.argv[2] == "peek":
        # $D4 = read a byte from a given flash bank: lo, hi, bank -> 00 (ack), 00 data. Read-only.
        print("phase 2: reading bank 0 $FFFE/$FFFF every 0.25 s for 15 s (08:01 image has 40 FD)", flush=True)
        t1 = time.time()
        last = None
        while time.time() - t1 < 15:
            out = []
            for a in (0xFFFE, 0xFFFF):
                s.reset_input_buffer()
                s.write(bytes([0xD4, a & 0xFF, a >> 8, 0]))
                r = b""
                end = time.time() + 0.15
                while time.time() < end and len(r) < 3:
                    r += s.read(3)
                out.append(r.hex(' ') or "-")
            line = " | ".join(out)
            if line != last:
                print(f"  {time.time() - t0:6.2f} s  $FFFE: {out[0]:10}  $FFFF: {out[1]}", flush=True)
                last = line
            time.sleep(0.1)
    else:
        print("phase 2: listening only, 15 s", flush=True)
        t1 = time.time()
        while time.time() - t1 < 15:
            r = s.read(64)
            if r:
                print(f"  {time.time() - t0:6.2f} s  <- {r.hex(' ')}", flush=True)
    print("done")


if __name__ == "__main__":
    main()
