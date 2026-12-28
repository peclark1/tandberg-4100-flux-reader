#!/usr/bin/env python3
"""Head-offset sweep on a REVERSE track (default track 1), through the recovery app's own drive layer.

Question (2026-12-28, SLR5): track 0 (forward) decodes well, track 1 (reverse) barely - timing quality 2-3,
most blocks not even found. Is the head off the reverse track (an SLR5 head built for much narrower tracks
would be far more sensitive to that than the 4100's), or is it something offset cannot fix?

Steps, every motion captured (no motion without a running capture), tape stopped on any error or Ctrl-C:
  1. prime (rewind, one-block read, rewind), as the app's Setup does
  2. head to TRACK at offset 0; forward for LEAD seconds (against the track's direction: positioning only)
  3. for each offset: head to TRACK at that offset (tape stopped), reverse SECONDS (the measurement),
     forward SECONDS back to the same spot, rest REST seconds
  4. head back to offset 0, rewind
Then decode:   python3 tools/offset_quality.py OUTDIR --blocks 17000-35000 --watch ""

    python3 tools/reverse_offset_sweep.py OUTDIR [--track 1] [--seconds 8] [--offsets 0 4 -4 2 -2 0]

Scratch or already-recovered cartridge only, write-protected. Offsets: firmware units, -4..+4.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.drive import FORWARD, REVERSE  # noqa: E402
from qicrecover.real import RealDrive  # noqa: E402


def run(d, path, direction, secs):
    d.start_capture(path)
    try:
        if not d.capture_alive():
            raise RuntimeError(f"capture did not start: {d.capture_problem()}")
        d.move(direction)
        t_end = time.time() + secs
        while time.time() < t_end:
            if not d.capture_alive():
                raise RuntimeError(f"capture died: {d.capture_problem()}")
            d.position()
            time.sleep(0.2)
    finally:
        d.stop()
        time.sleep(0.5)
        d.stop_capture()
    return os.path.getsize(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir")
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--tape", default="/dev/nst0")
    ap.add_argument("--track", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=8)
    ap.add_argument("--lead", type=float, default=12, help="seconds forward from BOT before the first pass")
    ap.add_argument("--rest", type=float, default=10)
    ap.add_argument("--offsets", type=int, nargs="+", default=[0, 4, -4, 2, -2, 0])
    a = ap.parse_args()
    if a.track % 2 == 0:
        sys.exit("use an odd (reverse) track")
    if any(abs(o) > 4 for o in a.offsets):
        sys.exit("offsets must be within -4..+4")
    if a.lead < a.seconds + 2:
        sys.exit("--lead must be at least --seconds + 2 (the reverse passes must not reach BOT)")
    os.makedirs(a.outdir, exist_ok=True)
    d = RealDrive(port=a.port, tape=a.tape)
    print(d.open())
    try:
        print("prime:", d.prime())
        print(f"cartridge: {d.cartridge()}")
        d.seek_track(a.track, 0)
        print(f"lead-in: {a.lead:.0f} s forward on track {a.track} (positioning)")
        run(d, os.path.join(a.outdir, "lead_fwd.bin"), FORWARD, a.lead)
        for i, off in enumerate(a.offsets, 1):
            if i > 1:
                print(f"   rest {a.rest:.0f} s")
                time.sleep(a.rest)
            d.seek_track(a.track, off)
            tag = f"m{-off}" if off < 0 else f"p{off}"
            path = os.path.join(a.outdir, f"pass{i:02d}_off_{tag}.bin")
            size = run(d, path, REVERSE, a.seconds)
            print(f"pass {i}: offset {off:+d}, reverse {a.seconds:.0f} s -> {os.path.basename(path)} "
                  f"({size / 1e6:.0f} MB)", flush=True)
            run(d, os.path.join(a.outdir, f"back{i:02d}.bin"), FORWARD, a.seconds)
    except KeyboardInterrupt:
        print("cancelled")
    finally:
        try:
            d.stop()
            d.seek_track(a.track, 0)
        except Exception as e:  # noqa: BLE001 - still rewind and close
            print(f"(cleanup: {e})")
        d.close()
        os.system(f"mt -f {a.tape} rewind 2>/dev/null || sudo -n mt -f {a.tape} rewind")
    print(f"\ndecode:  python3 tools/offset_quality.py {a.outdir} --blocks 17000-35000 --watch \"\"")


if __name__ == "__main__":
    main()
