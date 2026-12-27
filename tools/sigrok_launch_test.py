#!/usr/bin/env python3
"""Which way of launching sigrok-cli makes a continuous capture stop at once? (tape stopped; nothing moves)

2026-12-27: sigrok-cli run from a terminal streamed 10 s fine, but started by qicrecover/real.py it ended
within milliseconds (exit 0, SR_DF_END). This starts it several ways, 5 s each, and reports how much it got.

    python3 tools/sigrok_launch_test.py [SERIAL_PORT]

With SERIAL_PORT (e.g. /dev/ttyUSB0) it also runs the app's order: service port opened and unlocked first,
then the capture started - once with the port left open (as the app does) and once closed again before.
"""
import os
import subprocess
import sys
import tempfile
import time

BASE = ["sigrok-cli", "-d", "fx2lafw", "--config", "samplerate=16m", "--channels", "D0,D1,D2,D3,D4",
        "--continuous", "-O", "binary"]
SECS = 5


def run(name, loglevel, new_session, stdout_null, stderr_file, stdin="pipe"):
    d = tempfile.mkdtemp()
    out, log = os.path.join(d, "c.bin"), os.path.join(d, "c.log")
    cmd = BASE[:1] + (["-l", "3"] if loglevel else []) + BASE[1:] + ["-o", out]
    lf = open(log, "wb") if stderr_file else None
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin == "pipe" else None,
                         stdout=subprocess.DEVNULL if stdout_null else None,
                         stderr=lf if stderr_file else subprocess.DEVNULL,
                         start_new_session=new_session)
    t0 = time.time()
    while time.time() - t0 < SECS and p.poll() is None:
        time.sleep(0.1)
    died = p.poll() is not None
    lasted = time.time() - t0
    if not died:
        p.send_signal(2)
        p.wait(10)
    if p.stdin:
        p.stdin.close()
    if lf:
        lf.close()
    size = os.path.getsize(out) if os.path.exists(out) else 0
    tail = ""
    if stderr_file and os.path.exists(log):
        lines = [l for l in open(log, errors="replace").read().splitlines() if l.strip()]
        tail = " / ".join(lines[-2:])
    for f in (out, log):
        if os.path.exists(f):
            os.remove(f)
    os.rmdir(d)
    verdict = f"DIED after {lasted:.2f} s (exit {p.returncode})" if died else "ok"
    print(f"{name:<52} {size / 1e6:8.1f} MB  {verdict}" + (f"   [{tail[:90]}]" if died and tail else ""),
          flush=True)
    time.sleep(1)


def with_port(name, port, keep_open):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import svcport
    p = svcport.Port(port, 19200, 0.5, False)
    r = p.unlock()
    if not keep_open:
        p.s.close()
    run(f"{name} (unlock reply {r.hex()})", True, True, True, True)
    if keep_open:
        p.s.close()


def main():
    print(f"each run {SECS} s at 16 MHz; a full run is about {16 * SECS} MB\n")
    if len(sys.argv) > 1:
        with_port("port open + unlocked, left open, then capture", sys.argv[1], True)
        with_port("port open + unlocked, closed, then capture", sys.argv[1], False)
        with_port("port open + unlocked, left open, then capture", sys.argv[1], True)
    run("plain (like the terminal)", False, False, False, False)
    run("+ new session (start_new_session)", False, True, False, False)
    run("+ stdout to /dev/null", False, False, True, False)
    run("+ messages to a file", False, False, False, True)
    run("+ -l 3 (info logging) to a file", True, False, False, True)
    run("all of them = what real.py does", True, True, True, True)
    run("all except -l 3", False, True, True, True)


if __name__ == "__main__":
    main()
