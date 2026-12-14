#!/usr/bin/env python3
"""Soak-test the flux capture the way the app runs it, with the tape STOPPED.

The analyzer alone ran 3 x 120 s without a dropout (2026-12-14), but in the app two of seven passes lost
the capture (sigrok-cli: SR_DF_END, exit 0). This runs the app's capture (RealDrive.start_capture) and,
with --poll, the app's counter polling over the service port (4 times a second), so the polling can be
told apart from the tape motor. Nothing here moves the tape.

    python3 tools/capture_soak.py PORT [--poll] [--seconds 120] [--runs 3] [--dir /tmp]
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.real import RealDrive  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--poll", action="store_true", help="poll the position counter 4x/s like a pass does")
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--dir", default="/tmp")
    a = ap.parse_args()
    d = RealDrive(port=a.port)
    d.open()
    try:
        for i in range(1, a.runs + 1):
            path = os.path.join(a.dir, f"soak{i}.cap")
            d.start_capture(path)
            t0, polls, died = time.time(), 0, None
            while time.time() - t0 < a.seconds:
                if not d.capture_alive():
                    died = time.time() - t0
                    break
                if a.poll:
                    d._raw()
                    polls += 1
                time.sleep(0.25)
            why = d.capture_problem() if died else ""
            d.stop_capture()
            size = os.path.getsize(path)
            print(f"run {i}: {'DIED after %.0f s' % died if died else 'ok'}, {size / 16e6:.1f} s of samples, "
                  f"{polls} polls" + (f" - {why}" if why else ""), flush=True)
            os.remove(path)
            time.sleep(2)
    finally:
        d.stop_capture()


if __name__ == "__main__":
    main()
