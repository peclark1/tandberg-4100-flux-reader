"""Recovery engine: survey -> map -> plan -> gentle re-reads -> export, with the safety interlocks.

All tape motion goes through Engine._pass(), which enforces:
  * capture must be running before the tape moves; capture dies -> stop at once
  * every exit path stops the tape (exceptions, STOP, client disconnect)
  * minimum rest between motions; wear budget per region
  * turnarounds kept out of the end zones
  * slip check: tachometer counter vs block positions on tape
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Callable, Dict, List, Optional

from .drive import FORWARD, REVERSE, Cartridge, DriveBackend, DriveError

UNREAD, GOOD, RECOVERED, BAD, BLANK = 0, 1, 2, 3, 4
STATE_NAMES = {UNREAD: "unread", GOOD: "good", RECOVERED: "recovered", BAD: "bad", BLANK: "blank"}


class Stopped(Exception):
    pass


class Interlock(Exception):
    pass


@dataclass
class Settings:
    min_rest_s: float = 20.0          # rest between motions
    reverse_rest_s: float = 30.0      # rest before reversing direction
    wear_budget: int = 3              # extra passes allowed per region
    runup_counts: float = 250.0       # approach distance before a region
    margin_counts: float = 120.0      # distance carried past a region
    end_zone_counts: float = 600.0    # no turnarounds this close to BOT/EOT
    slip_limit_counts: float = 60.0   # tolerated drift of counter vs tape over one pass
    region_gap_counts: float = 40.0   # bad blocks closer than this form one region
    multipass_max_shared: int = 2     # bytes lost in every reading that the CRC search can still resolve
    poll_s: float = 0.25


@dataclass
class Region:
    id: int
    track: int
    start: float
    end: float
    addrs: List[int]
    unrecovered: int
    passes: int = 0
    budget: int = 3

    def to_dict(self):
        d = asdict(self)
        d["first_addr"], d["last_addr"], d["blocks"] = min(self.addrs), max(self.addrs), len(self.addrs)
        del d["addrs"]
        return d


class Engine:
    def __init__(self, backend: DriveBackend, project_dir: str, emit: Callable[[dict], None] = lambda e: None,
                 settings: Optional[Settings] = None):
        self.b = backend
        self.dir = project_dir
        os.makedirs(os.path.join(project_dir, "passes"), exist_ok=True)
        self.emit = emit
        self.s = settings or Settings()
        self.cart: Optional[Cartridge] = None
        self.state = "new"
        self.action = None
        self.stop_flag = threading.Event()
        self.lock = threading.RLock()
        self.blocks_lock = threading.Lock()
        self.db = sqlite3.connect(os.path.join(project_dir, "blocks.sqlite"), check_same_thread=False)
        self._init_db()
        self.blocks: Dict[tuple, dict] = {}       # (track, addr) -> {"state","reads","fails":[set],"src"}
        self.track_done = set()
        self.track_blank = set()
        self.regions: List[Region] = []
        self.plan: List[dict] = []
        self.last_motion_end = None
        self.last_direction = None
        self.pass_count = 0
        self.motion_log = open(os.path.join(project_dir, "motion.log"), "a")
        self._load()

    # ------------------------------------------------------------------ persistence
    def _init_db(self):
        c = self.db
        c.execute("create table if not exists passes(id integer primary key, kind text, track int, direction text,"
                  " start_pos real, end_pos real, t0 real, t1 real, capture text, result text, note text)")
        c.execute("create table if not exists readings(pass_id int, track int, addr int, pos real, ok int,"
                  " bad text, source text)")
        c.commit()

    def _save(self):
        meta = {"state": self.state, "cartridge": self.cart.to_dict() if self.cart else None,
                "settings": asdict(self.s), "track_done": sorted(self.track_done),
                "track_blank": sorted(self.track_blank), "plan": self.plan,
                "regions": [asdict(r) for r in self.regions]}
        with open(os.path.join(self.dir, "project.json"), "w") as f:
            json.dump(meta, f, indent=1)

    def _load(self):
        p = os.path.join(self.dir, "project.json")
        if not os.path.exists(p):
            return
        meta = json.load(open(p))
        self.state = meta.get("state", "new")
        if meta.get("cartridge"):
            self.cart = Cartridge(**meta["cartridge"])
        self.track_done = set(meta.get("track_done", []))
        self.track_blank = set(meta.get("track_blank", []))
        self.plan = meta.get("plan", [])
        self.regions = [Region(**r) for r in meta.get("regions", [])]
        for (track, addr, ok, bad, src) in self.db.execute("select track, addr, ok, bad, source from readings"):
            self._merge(track, addr, bool(ok), json.loads(bad), src)
        self.pass_count = self.db.execute("select count(*) from passes").fetchone()[0]

    # ------------------------------------------------------------------ events / logging
    def log(self, msg, level="info"):
        self.emit({"event": "log", "level": level, "msg": msg, "t": time.time()})

    def _set_state(self, state, action=None):
        self.state, self.action = state, action
        self._save()
        self.emit({"event": "state", "state": state, "action": action})

    def _motion(self, what, **kw):
        line = json.dumps({"t": time.time(), "sim_t": self.b.now(), "what": what, **kw})
        self.motion_log.write(line + "\n")
        self.motion_log.flush()
        self.emit({"event": "motion", "what": what, **kw})

    def request_stop(self):
        self.stop_flag.set()

    def _check_stop(self):
        if self.stop_flag.is_set():
            raise Stopped()

    # ------------------------------------------------------------------ block merging
    def _merge(self, track, addr, ok, bad, src):
        with self.blocks_lock:
            self._merge_locked(track, addr, ok, bad, src)

    def _merge_locked(self, track, addr, ok, bad, src):
        b = self.blocks.setdefault((track, addr), {"state": UNREAD, "reads": 0, "fails": [], "src": None})
        b["reads"] += 1
        if b["state"] == GOOD:
            return
        if ok:
            b["state"] = GOOD if src == "flux" else RECOVERED
            b["src"] = src
            return
        b["fails"].append(set(bad))
        if len(b["fails"]) >= 2 and len(set.intersection(*b["fails"])) <= self.s.multipass_max_shared:
            b["state"], b["src"] = RECOVERED, "multipass"
        elif b["state"] != RECOVERED:
            b["state"] = BAD

    # ------------------------------------------------------------------ actions
    def setup(self, write_protected: bool):
        if not write_protected:
            raise Interlock("confirm the cartridge is write-protected (SAFE) first")
        with self.lock:
            self._set_state("setup", "opening drive")
            info = self.b.open()
            self.log("drive: " + ", ".join(f"{k}: {v}" for k, v in info.items()))
            self.cart = self.b.cartridge()
            self.log(f"cartridge: {self.cart.format}, {self.cart.tracks} tracks, "
                     f"track length {self.cart.track_length} counts")
            self._set_state("setup", "priming (one-block SCSI read, rewind)")
            self.b.prime()
            self._set_state("ready")
            return {"cartridge": self.cart.to_dict(), "info": info}

    def survey(self, tracks: Optional[List[int]] = None):
        """One non-stop pass per track, in the track's own direction, end to end."""
        self._need_cart()
        self.stop_flag.clear()
        todo = tracks if tracks is not None else [t for t in range(self.cart.tracks)
                                                  if t not in self.track_done and t not in self.track_blank]
        try:
            for t in todo:
                self._check_stop()
                self._set_state("surveying", f"track {t}")
                d = self.cart.direction(t)
                start_end = -120.0 if d == FORWARD else float(self.cart.track_length - 100)
                if abs(self.b.position() - start_end) > 2 * self.s.end_zone_counts:
                    back = REVERSE if d == FORWARD else FORWARD
                    self._pass("position", t, back, None, None, reason=f"wind to the start of track {t}")
                n = self._pass("survey", t, d, start=None, end=None, reason=f"survey track {t}")
                self.track_done.add(t)
                if n == 0:
                    self.track_blank.add(t)
                    self.log(f"track {t}: no data - end of recorded data")
                    for rest in range(t + 1, self.cart.tracks):
                        self.track_blank.add(rest)
                    break
            self.build_map()
            self._set_state("surveyed")
        except Stopped:
            self.log("survey stopped by user", "warn")
            self._set_state("paused")
        return self.summary()

    def build_map(self):
        """Group bad blocks into regions per track."""
        regions = []
        old = list(self.regions)
        for t in range(self.cart.tracks if self.cart else 0):
            bad = sorted(a for (tr, a), b in self.blocks.items() if tr == t and b["state"] == BAD)
            cur = []
            for a in bad:
                if cur and (a - cur[-1]) * self.cart.counts_per_block > self.s.region_gap_counts:
                    regions.append(self._region(t, cur, len(regions), old))
                    cur = []
                cur.append(a)
            if cur:
                regions.append(self._region(t, cur, len(regions), old))
        self.regions = regions
        self._save()
        self.emit({"event": "map", "summary": self.summary()})
        return [r.to_dict() for r in regions]

    def _region(self, t, addrs, idx, old):
        ps = [self.cart.block_position(t, a) for a in addrs]
        start, end = min(ps), max(ps) + self.cart.counts_per_block
        passes = max([o.passes for o in old if o.track == t and o.end >= start and o.start <= end] or [0])
        unrec = sum(1 for a in addrs if self.blocks[(t, a)]["state"] == BAD)
        return Region(idx, t, start, end, addrs, unrec, passes, self.s.wear_budget)

    def make_plan(self, budget: Optional[int] = None):
        """Gentle re-read steps for every region with unrecovered blocks, alternating direction."""
        self._need_cart()
        if budget is not None:
            self.s.wear_budget = budget
        self.build_map()
        plan = []
        for r in self.regions:
            r.budget = self.s.wear_budget
            left = r.budget - r.passes
            for k in range(max(0, left)):
                d = REVERSE if (k % 2 == 0) == (self.cart.direction(r.track) == FORWARD) else FORWARD
                plan.append({"region": r.id, "track": r.track, "direction": d,
                             "start": r.start, "end": r.end, "status": "pending"})
        self.plan = plan
        self._set_state("planned")
        return plan

    def run_plan(self):
        self._need_cart()
        self.stop_flag.clear()
        try:
            for i, step in enumerate(self.plan):
                self._check_stop()
                if step["status"] != "pending":
                    continue
                r = self._region_by_id(step["region"])
                if r is None or self._unrecovered(r) == 0:
                    step["status"] = "skipped (recovered)"
                    continue
                if r.passes >= r.budget:
                    step["status"] = "skipped (wear budget used)"
                    continue
                self._set_state("rereading", f"step {i + 1}/{len(self.plan)}: region {r.id} on track {r.track}")
                self._reread(r, step["direction"])
                step["status"] = "done"
                self._save()
            self.build_map()
            self._set_state("reread-done")
        except Stopped:
            self.log("re-read stopped by user", "warn")
            self._set_state("paused")
        except Interlock as e:
            self.log(f"interlock: {e}", "error")
            self._set_state("paused", str(e))
        return self.summary()

    def _reread(self, r: Region, direction):
        """Approach from a run-up outside the region, pass through, carry on past it."""
        L = self.cart.track_length
        lo = max(self.s.end_zone_counts, r.start - self.s.runup_counts)
        hi = min(L - self.s.end_zone_counts, r.end + self.s.runup_counts)
        stage, finish = (lo, hi + self.s.margin_counts) if direction == FORWARD else (hi, lo - self.s.margin_counts)
        here = self.b.position()
        if abs(here - stage) > self.cart.counts_per_block * 4:
            to_dir = FORWARD if stage > here else REVERSE
            self._pass("position", r.track, to_dir, None, stage, reason=f"approach region {r.id}")
        self._pass("reread", r.track, direction, None, finish, reason=f"re-read region {r.id}", region=r)

    def export(self):
        rep = os.path.join(self.dir, "report.txt")
        s = self.summary()
        with open(rep, "w") as f:
            f.write(json.dumps(s, indent=1))
        self.log(f"report written: {rep}")
        return {"report": rep, "summary": s}

    # ------------------------------------------------------------------ the one place the tape moves
    def _pass(self, kind, track, direction, start, end, reason, region: Optional[Region] = None):
        with self.lock:
            self._rest_if_needed(direction)
            self.b.seek_track(track)
            self.pass_count += 1
            pid = self.pass_count
            cap = os.path.join(self.dir, "passes", f"pass{pid:04d}_{kind}_t{track}_{direction}.cap")
            self.b.start_capture(cap)
            if not self.b.capture_alive():
                raise Interlock("capture is not running - tape not moved")
            p0, t0 = self.b.position(), self.b.now()
            self._motion("start", pass_id=pid, kind=kind, track=track, direction=direction, pos=p0, reason=reason)
            ended = "end of tape"
            try:
                self.b.move(direction)
                last_emit = 0
                while self.b.moving():
                    self.b.sleep(self.s.poll_s)
                    pos = self.b.position()
                    if self.stop_flag.is_set():
                        ended = "user stop"
                        raise Stopped()
                    if not self.b.capture_alive():
                        ended = "capture died"
                        raise Interlock("capture stopped while the tape was moving")
                    if end is not None and ((direction == FORWARD and pos >= end) or
                                            (direction == REVERSE and pos <= end)):
                        ended = "target reached"
                        break
                    if time.time() - last_emit > 0.1:
                        self.emit({"event": "head", "track": track, "pos": pos, "direction": direction, "pass": pid})
                        last_emit = time.time()
            finally:
                self.b.stop()
                p1 = self.b.position()
                cap = self.b.stop_capture()
                self.last_motion_end = self.b.now()
                self.last_direction = direction
                self._motion("stop", pass_id=pid, pos=p1, why=ended)
                self.emit({"event": "head", "track": track, "pos": p1, "direction": None, "pass": pid})
            rds = self.b.readings(cap)
            for rd in rds:
                self._merge(rd.track, rd.addr, rd.ok, rd.bad_bytes, rd.source)
            self.db.execute("insert into passes values(?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, kind, track, direction, p0, p1, t0, self.b.now(), cap,
                             json.dumps({"readings": len(rds), "ok": sum(r.ok for r in rds)}), reason))
            self.db.executemany("insert into readings values(?,?,?,?,?,?,?)",
                                [(pid, r.track, r.addr, r.position, int(r.ok), json.dumps(r.bad_bytes), r.source)
                                 for r in rds])
            self.db.commit()
            if region is not None:
                region.passes += 1
            for rr in self.regions:
                if rr is not region and rr.track == track and min(p0, p1) <= rr.start and max(p0, p1) >= rr.end:
                    rr.passes += 1
            self.emit({"event": "pass", "pass_id": pid, "kind": kind, "track": track, "direction": direction,
                       "readings": len(rds), "ok": sum(r.ok for r in rds), "why": ended})
            self.log(f"pass {pid} ({kind}, track {track} {direction}): {len(rds)} blocks read, "
                     f"{sum(r.ok for r in rds)} good; ended: {ended}")
            self._slip_check(rds, track)
            self._save()
            return len(rds)

    def _rest_if_needed(self, direction):
        if self.last_motion_end is None:
            return
        need = self.s.min_rest_s
        if self.last_direction and direction != self.last_direction:
            need = max(need, self.s.reverse_rest_s)
        left = need - (self.b.now() - self.last_motion_end)
        last = 0.0
        while left > 0:
            self._check_stop()
            if time.time() - last > 0.2:
                self.emit({"event": "rest", "seconds_left": round(left, 1), "of": need})
                last = time.time()
            step = min(1.0, left)
            self.b.sleep(step)
            left -= step
        self.emit({"event": "rest", "seconds_left": 0})

    def _slip_check(self, rds, track):
        pts = [(r.addr, getattr(r, "counter", float("nan"))) for r in rds]
        pts = [(a, c) for a, c in pts if not math.isnan(c)]
        if len(pts) < 20:
            return
        res = [c - self.cart.block_position(track, a) for a, c in pts]
        drift = abs(res[-1] - res[0])
        if drift > self.s.slip_limit_counts:
            self.log(f"tape slip suspected: counter drifted {drift:.0f} counts against the blocks", "error")
            raise Interlock(f"tape slip suspected ({drift:.0f} counts) - rest and inspect the cartridge")

    # ------------------------------------------------------------------ queries
    def _need_cart(self):
        if not self.cart:
            raise Interlock("run setup first")

    def _region_by_id(self, rid):
        return next((r for r in self.regions if r.id == rid), None)

    def _unrecovered(self, r: Region, snap=None):
        snap = snap if snap is not None else self._snapshot()
        return sum(1 for a in r.addrs if snap.get((r.track, a)) == BAD)

    def _snapshot(self):
        with self.blocks_lock:
            return {k: v["state"] for k, v in self.blocks.items()}

    def summary(self):
        counts = {n: 0 for n in STATE_NAMES.values()}
        for st in self._snapshot().values():
            counts[STATE_NAMES[st]] += 1
        return {"state": self.state, "blocks": counts, "passes": self.pass_count,
                "tracks_done": sorted(self.track_done), "tracks_blank": sorted(self.track_blank),
                "regions": len(self.regions),
                "unrecovered": sum(1 for st in self._snapshot().values() if st == BAD)}

    def map_data(self):
        """Run-length encoded block states per track for the GUI."""
        if not self.cart:
            return {"cartridge": None}
        snap = self._snapshot()
        rows = []
        for t in range(self.cart.tracks):
            if t in self.track_blank:
                rows.append([[0, self.cart.blocks_per_track, BLANK]])
                continue
            addrs = sorted(a for (tr, a) in snap if tr == t)
            row, run = [], None
            for a in addrs:
                st = snap[(t, a)]
                if run and run[2] == st and run[0] + run[1] == a:
                    run[1] += 1
                else:
                    run = [a, 1, st]
                    row.append(run)
            rows.append(row)
        for r in self.regions:
            r.unrecovered = self._unrecovered(r, snap)
        return {"cartridge": self.cart.to_dict(), "rows": rows,
                "regions": [r.to_dict() for r in self.regions], "plan": self.plan, "summary": self.summary()}
