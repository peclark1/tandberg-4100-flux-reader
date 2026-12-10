#!/usr/bin/env python3
"""Record a QFX capture from the qicflux_t41 Teensy firmware.

    python3 tools/qfx_capture.py /dev/ttyACM0 track00.qfx --seconds 120 --note "TDC4100 QIC-525 tape #7 pass 1"

Writes the QFX header (JSON) then copies the firmware's packet stream verbatim.  Stop with Ctrl-C
or --seconds.  Needs pyserial (pip install pyserial).
"""
import argparse
import json
import struct
import sys
import time

import serial  # pyserial

CHANNELS = {"FLUX": "pin10 <- RPLSTST (service header) via probe board",
            "AUX0": "pin2  <- stepper phase A", "AUX1": "pin3 <- stepper phase B",
            "AUX2": "pin4  <- stepper phase C", "AUX3": "pin5 <- stepper phase D",
            "AUX4": "pin6  <- write gate / write current enable (must stay inactive!)",
            "AUX5": "pin7  <- tape hole sensor", "AUX6": "pin8 <- capstan FG/tach", "AUX7": "pin9 <- spare"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("output")
    ap.add_argument("--seconds", type=float, default=0, help="0 = until Ctrl-C")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    s = serial.Serial(a.port, timeout=0.05)
    s.write(b"X")
    time.sleep(0.2)
    s.reset_input_buffer()
    meta = {"magic": "QFX1", "tick_hz": 150e6, "cpu_hz": 600e6, "device": "qicflux_t41",
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host_time": time.time(),
            "channels": CHANNELS, "note": a.note}
    t0 = time.time()
    n = 0
    with open(a.output, "wb") as f:
        js = json.dumps(meta).encode()
        f.write(b"QFX1" + struct.pack("<I", len(js)) + js)
        s.write(b"S")
        try:
            while not a.seconds or time.time() - t0 < a.seconds:
                b = s.read(1 << 20)
                if b:
                    f.write(b)
                    n += len(b)
                el = time.time() - t0
                sys.stderr.write(f"\r{el:7.1f} s  {n / 1e6:9.1f} MB  {n / max(el, 1e-3) / 1e6:5.2f} MB/s")
        except KeyboardInterrupt:
            pass
        s.write(b"X")
        time.sleep(0.2)
        f.write(s.read(1 << 20))
    sys.stderr.write("\ndone\n")


if __name__ == "__main__":
    main()
