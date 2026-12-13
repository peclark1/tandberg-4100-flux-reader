"""Simulated TDC 4100 + cartridge + analyzer, modelled on what was measured on the real drive.

Time is simulated: sleep() advances the simulated clock and sleeps real time divided by `speedup`, so a survey
of a whole cartridge takes seconds instead of half an hour.
"""
from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from typing import List, Optional

from .drive import FORWARD, REVERSE, Cartridge, DriveBackend, DriveError, Reading

IPS_COUNTS = 90 / 0.155          # 90 in/s at ~0.155 in per position count -> counts/s
BLOCK_BYTES = 512


@dataclass
class Zone:
    start: float                  # physical position (counts)
    end: float
    severity: float               # 0..1
    tracks: Optional[List[int]]   # None = every track (brake-band damage)
    passes: int = 0
    name: str = ""


class SimDrive(DriveBackend):
    def __init__(self, tracks=15, blocks_per_track=16000, written_fraction=0.55, seed=1,
                 speedup=40.0, analyzer_dropout=0.02, slip_after_passes=None, fmt="QIC-120"):
        self.rng = random.Random(seed)
        cpb = 2.68
        lead = 860
        self.cart = Cartridge(format=fmt, tracks=tracks, blocks_per_track=blocks_per_track,
                              track_length=int(2 * lead + blocks_per_track * cpb), lead_in=lead,
                              counts_per_block=cpb)
        total = tracks * blocks_per_track
        self.written = int(total * written_fraction)          # blocks written from track 0 onward
        self.speedup = speedup
        self.analyzer_dropout = analyzer_dropout
        self.slip_after_passes = slip_after_passes
        self.t = 0.0
        self.unlocked = False
        self.primed = False
        self.speed_index = 6                                    # power-up value (wrong until primed)
        self.head_track = 0
        self.pos = -120.0                                       # at BOT, as measured
        self.vel = 0.0
        self.motion_started = None
        self.capture = None
        self.capture_dead = False
        self.segments = []                                      # (track, from, to, direction, speed_ok)
        self.seg_start = None
        self.total_passes = 0
        self.slip = 0.0
        self.zones = self._make_zones()
        self.cores = {}                                         # (zone, track, addr) -> lost byte offsets

    # ---------------- damage model ----------------
    def _make_zones(self):
        L = self.cart.track_length
        z = [Zone(1440, 1480, 0.55, None, name="brake band (all tracks)"),
             Zone(L - 1700, L - 1670, 0.35, None, name="brake band, outer wrap")]
        for i in range(8):
            s = self.rng.uniform(2000, L - 2000)
            w = self.rng.uniform(3, 18)
            tr = [self.rng.randrange(self.cart.tracks)]
            z.append(Zone(s, s + w, self.rng.uniform(0.15, 0.8), tr, name=f"defect {i + 1}"))
        return z

    def block_pos(self, track, addr):
        return self.cart.block_position(track, addr)

    def blocks_on_track(self, track):
        n = self.written - track * self.cart.blocks_per_track
        return max(0, min(self.cart.blocks_per_track, n))

    # ---------------- backend API ----------------
    def open(self):
        self.unlocked = True
        return {"backend": "simulator", "analyzer": "ok (simulated)", "port": "unlocked (simulated)"}

    def close(self):
        self.stop()

    def cartridge(self):
        return self.cart

    def now(self):
        return self.t

    def sleep(self, seconds):
        self._advance(seconds)
        time.sleep(max(0.0, seconds / self.speedup))

    def _advance(self, dt):
        if self.vel:
            ramp = 0.3
            moving_dt = dt
            if self.motion_started is not None and self.t - self.motion_started < ramp:
                moving_dt = max(0.0, dt - (ramp - (self.t - self.motion_started)))
            self.pos += self.vel * moving_dt
            if self.slip_after_passes is not None and self.total_passes > self.slip_after_passes:
                self.slip += 0.05 * self.vel * moving_dt        # capstan counts more than the tape moves
            if self.pos >= self.cart.track_length - 100 and self.vel > 0:      # EOT zone: firmware stops
                self.pos = self.cart.track_length - 100
                self._end_segment(); self.vel = 0.0
            if self.pos <= -120 and self.vel < 0:                              # BOT
                self.pos = -120
                self._end_segment(); self.vel = 0.0
        if self.capture and not self.capture_dead and self.vel and \
                self.rng.random() < self.analyzer_dropout * dt / 10:
            self.capture_dead = True
        self.t += dt

    def prime(self):
        if self.vel:
            raise DriveError("prime while moving")
        self.primed = True
        self.speed_index = 5
        self.pos = -120.0
        self.t += 8.0                     # rewind + one-block read

    def seek_track(self, track):
        if self.vel:
            raise DriveError("seek while moving")
        if not 0 <= track < self.cart.tracks:
            raise DriveError(f"track {track} out of range")
        self.head_track = track
        self.t += 0.4

    def track(self):
        return self.head_track

    def position(self):
        self._advance(0)
        return self.pos + self.slip

    def moving(self):
        return None if not self.vel else (FORWARD if self.vel > 0 else REVERSE)

    def start_capture(self, path):
        self.capture = path
        self.capture_dead = False
        self.segments = []

    def capture_alive(self):
        return bool(self.capture) and not self.capture_dead

    def move(self, direction):
        if not self.unlocked:
            raise DriveError("service port locked")
        if self.vel:
            raise DriveError("already moving")
        speed = 1.0 if self.speed_index == 5 else 2.9       # unprimed: wrong speed (as seen on run 7/8)
        self.vel = IPS_COUNTS * speed * (1 if direction == FORWARD else -1)
        self.motion_started = self.t
        self.seg_start = (self.head_track, self.pos, direction, self.primed and self.speed_index == 5, self.slip)
        self.total_passes += 1
        self.t += 0.05

    def _end_segment(self):
        if self.seg_start and self.capture:
            tr, p0, d, ok, s0 = self.seg_start
            self.segments.append((tr, p0, self.pos, d, ok, not self.capture_dead, s0, self.slip))
            self._wear(tr, p0, self.pos)
        self.seg_start = None

    def stop(self):
        if self.vel:
            self._end_segment()
            self.vel = 0.0
            self.t += 0.4

    def stop_capture(self):
        path = self.capture
        if path is None:
            return None
        rds = self._readings_for(self.segments)
        with open(path, "w") as f:
            json.dump({"segments": self.segments, "readings": [r.__dict__ for r in rds]}, f)
        self.capture = None
        return path

    def readings(self, capture):
        with open(capture) as f:
            return [Reading(**r) for r in json.load(f)["readings"]]

    def inject_slip(self, counts):
        self.slip += counts

    # ---------------- reading model ----------------
    def _wear(self, track, a, b):
        lo, hi = min(a, b), max(a, b)
        for z in self.zones:
            if z.end >= lo and z.start <= hi and (z.tracks is None or track in z.tracks):
                z.passes += 1
                z.severity = min(1.0, z.severity + 0.03)

    def _damage(self, track, p0, p1):
        worst = None
        for i, z in enumerate(self.zones):
            if z.end >= p0 and z.start <= p1 and (z.tracks is None or track in z.tracks):
                if worst is None or z.severity > worst[1].severity:
                    worst = (i, z)
        return worst

    def _readings_for(self, segments):
        out = []
        cpb = self.cart.counts_per_block
        for tr, a, b, d, ok_speed, alive, s0, s1 in segments:
            n = self.blocks_on_track(tr)
            if n == 0:
                continue
            lo, hi = min(a, b), max(a, b)
            if tr % 2 == 0:
                i0 = int((lo - self.cart.lead_in) / cpb) + 1
                i1 = int((hi - self.cart.lead_in) / cpb) - 1
            else:
                top = self.cart.track_length - self.cart.lead_in
                i0 = int((top - hi) / cpb) + 1
                i1 = int((top - lo) / cpb) - 1
            i0, i1 = max(0, i0), min(n - 1, i1)
            reverse_read = (d == FORWARD) != (tr % 2 == 0)
            span = (b - a) or 1.0
            for addr in range(i0, i1 + 1):
                p = self.block_pos(tr, addr)
                ctr = p + s0 + (s1 - s0) * (p - a) / span
                if not ok_speed:
                    out.append(Reading(tr, addr, p, False, list(range(BLOCK_BYTES)), "flux", 0.0, ctr))
                    continue
                dmg = self._damage(tr, p, p + cpb)
                if dmg is None:
                    out.append(Reading(tr, addr, p, True, [], "flux", 1.0, ctr))
                    continue
                zi, z = dmg
                sev = z.severity * (1.1 if reverse_read else 1.0)
                core_n = int(max(0.0, sev - 0.45) * 12)                       # truly lost bytes
                key = (zi, tr, addr)
                core = self.cores.setdefault(key, sorted(self.rng.sample(range(BLOCK_BYTES), 12)))[:core_n]
                if not core and self.rng.random() > sev:
                    src = "dpll-retry" if self.rng.random() < sev else "flux"
                    out.append(Reading(tr, addr, p, True, [], src, 1.0 - sev / 2, ctr))
                    continue
                extra = self.rng.sample(range(BLOCK_BYTES), self.rng.randint(1, 1 + int(sev * 10)))
                out.append(Reading(tr, addr, p, False, sorted(set(core) | set(extra)), "flux",
                                   max(0.0, 1.0 - sev), ctr))
        return out
