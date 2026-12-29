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
    best_offset: dict = None      # track -> head offset (steps) that reads this damage best


class SimDrive(DriveBackend):
    def __init__(self, tracks=15, blocks_per_track=16000, written_fraction=0.55, seed=1,
                 speedup=40.0, analyzer_dropout=0.02, slip_after_passes=None, fmt="QIC-120", slack_counts=350, write_offset=0,
                 head_fouling_after=None):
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
        self.dead_pos = None         # where the capture died: nothing after it is in the capture
        self.die_at = None           # test hook: the capture dies when the tape passes this position
        self.segments = []                                      # (track, from, to, direction, speed_ok)
        self.seg_start = None
        self.total_passes = 0
        self.slip = 0.0
        self.slack = 0.0                 # loose tape in the cartridge (counts); makes the tape slip on the capstan
        self.slack_counts = slack_counts
        self.write_offset = write_offset  # tape written on a drive whose head sat this many steps off
        self.head_fouling_after = head_fouling_after   # oxide builds up on the head after this many passes:
                                                       # every block scores lower from then on
        # timing quality: about 38 on clean tape at the track centre (10 Dec capture, 24 MHz); falls off as the
        # head moves away from where the track was written; noisy block to block (sd ~2.5, as measured)
        self.q_base = 38.0
        self.head_offset = 0
        self.jogging = False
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
        # Damage across the whole tape width (brake band) gains little from moving the head. Narrow defects
        # often sit nearer one edge of the track, so a small offset reads past them better.
        for zone in z:
            zone.best_offset = {t: (0 if zone.tracks is None and self.rng.random() < 0.7
                                    else self.rng.choice([-2, -1, -1, 0, 1, 1, 2]))
                                for t in range(self.cart.tracks)}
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
            if self.jogging:
                moving_dt = dt                                  # slow jog: no ramp to speak of
            self.pos += self.vel * moving_dt
            if (self.slip_after_passes is not None and self.total_passes > self.slip_after_passes
                    and not self.slack and not self.jogging):
                self.slack = self.slack_counts                  # the tape has gone loose in the cartridge
                self.slip_after_passes = None
            if self.slack > 0:
                if self.jogging:                                # slow motion lets the belt take the slack up
                    self.slack = max(0.0, self.slack - 0.8 * abs(self.vel) * moving_dt)
                else:
                    self.slip += 0.30 * self.vel * moving_dt    # capstan counts more than the tape moves (well past the
                                                                # few % a worn belt varies by)
            if self.pos >= self.cart.track_length - 100 and self.vel > 0:      # EOT zone: firmware stops
                self.pos = self.cart.track_length - 100
                self._end_segment(); self.vel = 0.0
            if self.pos <= -120 and self.vel < 0:                              # BOT
                self.pos = -120
                self._end_segment(); self.vel = 0.0
                self.slip = 0.0                                 # counter re-zeros at BOT (-120)
        if self.capture and not self.capture_dead and self.vel and (
                self.rng.random() < self.analyzer_dropout * dt / 10 or
                (self.die_at is not None and (self.pos - self.die_at) * self.vel >= 0)):
            self.capture_dead = True
            self.dead_pos = self.pos
            self.die_at = None
        self.t += dt

    def prime(self):
        if self.vel:
            raise DriveError("prime while moving")
        self.primed = True
        self.speed_index = 5
        self.pos = -120.0
        self.t += 8.0                     # rewind + one-block read

    def capabilities(self):
        return {"head_offset_steps": 2, "jog": True, "slow_jog": True, "slip_check": True,
                "time_scale": self.speedup}

    def seek_track(self, track, offset=0):
        if self.vel:
            raise DriveError("seek while moving")
        if not 0 <= track < self.cart.tracks:
            raise DriveError(f"track {track} out of range")
        if abs(offset) > 2:
            raise DriveError("head offset out of range")
        self.head_track = track
        self.head_offset = offset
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
        self.dead_pos = None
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
        self.seg_start = (self.head_track, self.pos, direction, self.primed and self.speed_index == 5, self.slip,
                          self.head_offset)
        self.total_passes += 1
        self.t += 0.05

    def _end_segment(self):
        if self.seg_start and self.capture:
            tr, p0, d, ok, s0, off = self.seg_start
            p1 = self.dead_pos if self.capture_dead and self.dead_pos is not None else self.pos
            self.segments.append((tr, p0, p1, d, ok, not self.capture_dead, s0, self.slip, off))
            self._wear(tr, p0, self.pos)
        self.seg_start = None

    def stop(self):
        if self.vel:
            self._end_segment()
            self.vel = 0.0
            self.t += 0.4

    def jog(self, direction, seconds):
        """Slow manual motion: about a third of read speed, at most 2 s."""
        if not self.unlocked:
            raise DriveError("service port locked")
        if self.vel:
            raise DriveError("already moving")
        self.jogging = True
        self.vel = IPS_COUNTS * 0.3 * (1 if direction == FORWARD else -1)
        try:
            left = max(0.0, min(2.0, seconds))
            while left > 0 and self.vel:
                step = min(0.1, left)
                self.sleep(step)
                left -= step
        finally:
            self.vel = 0.0
            self.jogging = False
            self.t += 0.2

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
        for tr, a, b, d, ok_speed, alive, s0, s1, off in segments:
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
            miss_q = abs(off - self.write_offset)
            q_mean = self.q_base - (0.0 if miss_q == 0 else 6.0 + 9.0 * (miss_q - 1)) - (1.5 if reverse_read else 0)
            if self.head_fouling_after is not None and self.total_passes > self.head_fouling_after:
                q_mean *= 0.6
            for addr in range(i0, i1 + 1):
                p = self.block_pos(tr, addr)
                ctr = p + s0 + (s1 - s0) * (p - a) / span
                q = max(0.0, self.rng.gauss(q_mean, 2.5))
                if not ok_speed:
                    out.append(Reading(tr, addr, p, False, list(range(BLOCK_BYTES)), "flux", 0.0, ctr, 40))
                    continue
                dmg = self._damage(tr, p, p + cpb)
                miss = abs(off - self.write_offset)                       # how far the head is off the track
                if dmg is None and miss and self.rng.random() < 0.06 * miss ** 2:
                    dmg = (-1, Zone(p, p + cpb, 0.5 + 0.1 * miss, [tr], name="off-track",
                                    best_offset={tr: self.write_offset}))
                if dmg is None:
                    if off and self.rng.random() < 0.004 * abs(off):      # off-track: weaker signal
                        out.append(Reading(tr, addr, p, False, sorted(self.rng.sample(range(BLOCK_BYTES), 2)),
                                           "flux", round(q * 0.7, 1), ctr, 2))
                    else:
                        out.append(Reading(tr, addr, p, True, [], "flux", round(q, 1), ctr, 0))
                    continue
                zi, z = dmg
                sev = z.severity * (1.1 if reverse_read else 1.0)
                best = z.best_offset.get(tr, 0) + (self.write_offset if zi >= 0 else 0)
                if off == best and best != 0:
                    sev -= 0.22                                 # head moved onto the better part of the track
                else:
                    sev += 0.06 * abs(off - best)
                core_n = int(max(0.0, sev - 0.45) * 12)                       # truly lost bytes
                key = (zi, tr, addr)
                core = self.cores.setdefault(key, sorted(self.rng.sample(range(BLOCK_BYTES), 12)))[:core_n]
                if not core and self.rng.random() > sev:
                    src = "dpll-retry" if self.rng.random() < sev else "flux"
                    out.append(Reading(tr, addr, p, True, [], src, round(q * (1 - sev / 2), 1), ctr,
                                       int(sev * 4)))
                    continue
                extra = self.rng.sample(range(BLOCK_BYTES), self.rng.randint(1, 1 + int(sev * 10)))
                lost = sorted(set(core) | set(extra))
                out.append(Reading(tr, addr, p, False, lost, "flux", 0.0, ctr, 3 + len(lost)))
        return out
