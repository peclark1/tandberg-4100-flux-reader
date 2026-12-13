"""Real TDC 4100 backend: service port (tools/svcport.py), SCSI via mt/dd, FX2 analyzer via sigrok-cli,
decoding via qicflux. EXPERIMENTAL: assembled from the pieces proven by hand on 2026-12-11; head seek is
limited to track 0 until the register-call command is implemented.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import List, Optional

from .drive import FORWARD, REVERSE, Cartridge, DriveBackend, DriveError, Reading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, ".."))

POS_ADDR = 0x3563          # signed 32-bit physical position (tachometer)
SPEED_NOW, SPEED_FMT = 0x2880, 0x205E
LAST_TRACK = 0x3713


class RealDrive(DriveBackend):
    def __init__(self, port="/dev/ttyUSB0", tape="/dev/nst0", rate="16m", fmt="QIC-120"):
        self.port_name, self.tape, self.rate, self.fmt = port, tape, rate, fmt
        self.p = None
        self.sig: Optional[subprocess.Popen] = None
        self.capture_path = None
        self.direction = None
        self.capture_dirs = {}
        self.samples = []            # (wall time, position) during capture

    # --- helpers
    def _sudo(self, *cmd):
        return subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True)

    def _peek32(self, addr):
        v = 0
        for i in range(4):
            v = (v << 8) | self.p.peek(addr + i)
        return v - (1 << 32) if v & 0x80000000 else v

    # --- API
    def open(self):
        import svcport
        self.p = svcport.Port(self.port_name, 19200, 0.5, False)
        r = self.p.unlock()
        if r[:1] != b"\x00":
            raise DriveError(f"service port did not unlock (reply {r.hex() or 'none'})")
        return {"backend": "real", "port": f"{self.port_name} unlocked", "tape": self.tape}

    def close(self):
        try:
            self.stop()
        finally:
            if self.sig and self.sig.poll() is None:
                self.sig.send_signal(signal.SIGINT)

    def cartridge(self):
        last = self.p.peek(LAST_TRACK)
        tracks = last + 1 if 0 < last < 40 else 15
        return Cartridge(format=self.fmt, tracks=tracks, blocks_per_track=16000,
                         track_length=int(2 * 860 + 16000 * 2.68), lead_in=860, counts_per_block=2.68)

    def prime(self):
        for cmd in (["mt", "-f", self.tape, "rewind"],
                    ["dd", f"if={self.tape}", "of=/dev/null", "bs=512", "count=1"],
                    ["mt", "-f", self.tape, "rewind"]):
            r = self._sudo(*cmd)
            if r.returncode and cmd[0] == "mt":
                raise DriveError(f"{' '.join(cmd)} failed: {r.stderr.strip()}")
        fmt, cur = self.p.peek(SPEED_FMT), self.p.peek(SPEED_NOW)
        if fmt != cur:
            raise DriveError(f"speed index {cur} != cartridge read speed {fmt} after prime")

    def capabilities(self):
        # Head offset needs the head-step routine ($43/$44, $7ACF) worked out; slow jog needs a tested slower
        # speed index; slip check needs the counter recorded during motion. Until then: normal-speed jog only.
        return {"head_offset_steps": 0, "jog": True, "slow_jog": False, "slip_check": False}

    def jog(self, direction, seconds):
        self.move(direction)
        try:
            time.sleep(max(0.0, min(2.0, seconds)))
        finally:
            self.stop()

    def seek_track(self, track, offset=0):
        if offset:
            raise DriveError("head offset not implemented on the real drive yet")
        if track != 0:
            raise DriveError("head seek beyond track 0 not implemented yet (needs register call to $7ACF)")

    def track(self):
        return self.p.peek(0x0066)

    def position(self):
        return float(self._peek32(POS_ADDR))

    def moving(self):
        return self.direction

    def start_capture(self, path):
        self.cap_path = path
        self.capture_path = path
        self.sig = subprocess.Popen(
            ["sigrok-cli", "-d", "fx2lafw", "--config", f"samplerate={self.rate}", "--channels",
             "D0,D1,D2,D3,D4", "--continuous", "-O", "binary", "-o", path],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
        t0 = time.time()
        while time.time() - t0 < 10:
            if os.path.exists(path) and os.path.getsize(path) > 8_000_000:
                self.samples = []
                return
            if self.sig.poll() is not None:
                break
            time.sleep(0.1)
        self.stop_capture()
        raise DriveError("analyzer did not start streaming")

    def capture_alive(self):
        return self.sig is not None and self.sig.poll() is None

    def stop_capture(self):
        if self.sig and self.sig.poll() is None:
            self.sig.send_signal(signal.SIGINT)
            try:
                self.sig.wait(10)
            except subprocess.TimeoutExpired:
                self.sig.kill()
        self.sig = None
        return self.capture_path

    def move(self, direction):
        code = 0x40 if direction == FORWARD else 0x41
        self.p.s.timeout = 15
        r = self.p.xfer(bytes([code]), 1)
        if r != b"\x00":
            self.stop()
            raise DriveError(f"motion command refused (reply {r.hex() or 'none'})")
        self.direction = direction
        self.capture_dirs[getattr(self, "cap_path", None)] = direction

    def stop(self):
        if self.p:
            self.p.s.timeout = 15
            self.p.xfer(b"\x42", 1)
        self.direction = None

    def sleep(self, seconds):
        time.sleep(seconds)

    def now(self):
        return time.time()

    def readings(self, capture) -> List[Reading]:
        from qicflux import formats as F
        from qicflux.fluxio import open_flux
        from qicflux.pipeline import decode_capture
        fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150, "QIC-525": F.QIC525}.get(self.fmt, F.QIC120)
        sr = float(self.rate.rstrip("m")) * 1e6
        d = self.capture_dirs.get(capture)
        rev = d is not None and d != self.cartridge().direction(self.track())
        blocks = decode_capture(open_flux(capture, samplerate=sr, channel=0, edges="rising"), fmt,
                                capture=capture, reverse=rev, log=lambda *a: None)
        out = []
        nmax = self.cartridge().blocks_per_track
        for b in blocks:
            if not 0 <= b.addr < nmax:            # address field itself unreadable: nothing to attach it to
                continue
            bad = [i for i, m in enumerate(b.mask) if m] if not b.crc_ok else []
            out.append(Reading(track=self.track(), addr=b.addr, position=float("nan"), ok=bool(b.crc_ok),
                               bad_bytes=bad or ([] if b.crc_ok else list(range(16))), source=b.source,
                               quality=float(b.quality), missing_pulses=int(b.violations)))
        return out
