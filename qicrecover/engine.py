"""Recovery engine: survey -> map -> plan -> gentle re-reads -> export, with the safety interlocks.

All tape motion goes through Engine._pass(), which enforces:
  * capture must be running before the tape moves; capture dies -> stop at once, keep what was read,
    and resume from there with a new capture (Settings.capture_resumes times, then a safety stop)
  * every exit path stops the tape (exceptions, STOP, client disconnect)
  * minimum rest between motions; wear budget per region
  * turnarounds kept out of the end zones
  * slip check: tachometer counter vs block positions on tape
"""
from __future__ import annotations

import collections
import json
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Callable, Dict, List, Optional

from . import condition as cond
from .drive import FORWARD, REVERSE, Cartridge, DriveBackend, DriveError, offset_choices

UNREAD, GOOD, RECOVERED, BAD, BLANK = 0, 1, 2, 3, 4
STATE_NAMES = {UNREAD: "unread", GOOD: "good", RECOVERED: "recovered", BAD: "bad", BLANK: "blank"}


class Stopped(Exception):
    pass


class Interlock(Exception):
    pass


class Paused(Stopped):
    """Soft stop: taken only between passes, never with the tape moving."""


# Read speed 90 in/s; the position counter is about 0.155 in per count (from ~2.68 counts per block).
# Used only for time estimates.
COUNTS_PER_S = 90 / 0.155
INCH_PER_COUNT = 0.155


@dataclass
class Settings:
    min_rest_s: float = 20.0          # rest between motions
    reverse_rest_s: float = 30.0      # rest before reversing direction
    wear_budget: int = 3              # extra passes allowed per region
    runup_counts: float = 250.0       # approach distance before a region (alignment sweeps)
    reread_runup_counts: float = 1500.0  # re-reads: pass-to-pass tape speed varies a few % on a worn cartridge
    margin_counts: float = 120.0      # distance carried past a region
    reread_margin_counts: float = 600.0
    end_zone_counts: float = 600.0    # no turnarounds this close to BOT/EOT
    first_read_limit_frac: float = 0.20  # first read of a track (no reference of its own): gross failures only
    slip_limit_counts: float = 150.0  # drift of counter vs tape always tolerated
    slip_limit_frac: float = 0.06     # ...plus this fraction of the distance travelled in the pass. 2026-12-27:
                                      # a belt-driven cartridge read at 2.75%, 3.3% and ~4.8% off its first
                                      # pass on passes that were fine; 2% stopped every one of them
    spacing_tolerance: float = 0.08   # block spacing may differ this much from nominal (tape from another drive)
    vary_head_offset: bool = False    # try small head offsets on later re-read attempts (if the drive can). Off:
                                      # 2026-12-27 a -2 offset on track 1 failed its check ("head did not reach
                                      # step 1640 ... offset 0/16"), and offsets recovered nothing on this tape
    jog_max_s: float = 2.0            # longest single manual jog
    align_blocks: int = 60            # good blocks measured per offset in an alignment sweep
    align_plateau: float = 3.0        # p10 quality within this many points of the best counts as on the plateau
    align_bad_margin: float = 0.01    # ... and a failed-block fraction within this of the cleanest offset
    capture_resumes: int = 3          # a pass whose capture drops out is resumed in place this many times
    region_gap_counts: float = 40.0   # bad blocks closer than this form one region
    whole_track: str = "auto"         # re-read a damaged track in whole passes instead of region by region:
                                      # "auto" (when cheaper on tape: see Engine._track_costs), "always", "never"
    whole_track_tracks: str = ""      # comma-separated tracks always re-read whole (overrides "auto"/"never")
    whole_track_min_regions: int = 8  # auto: this many damaged regions on a track -> whole-track passes
    whole_track_travel_frac: float = 0.75  # auto: ... or region passes travelling this fraction of whole passes
    plan_order: str = "sweep"         # "sweep": elevator order + nearby regions merged; "track": region by region
    merge_gap_counts: float = 4000.0  # regions on one track closer than this are read in one pass
    condition_monitor: bool = True    # compare timing quality with earlier reads of the same blocks; pause on a drop
    condition_drop_points: float = 4.0  # a drop counts when the median falls by at least this many points...
    condition_drop_frac: float = 0.20   # ...and by at least this fraction
    first_look_frac: float = 0.05     # first look: this fraction of track 0 from BOT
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
    passes: int = 0          # re-read attempts aimed at this region (counted against the wear budget)
    budget: int = 3
    wear: int = 0            # every pass of the tape over this region, including the survey and travel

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
        self.drive_ready = False      # setup ran in THIS run of the engine (a resumed project needs it again)
        self.seen_at = {}             # (track, addr) -> counter where the survey saw the block (good reads)
        self.spacing_learned = False  # counts_per_block taken from this cartridge's first surveyed track
        self.track_base = {}          # track -> tape block number before its first block (real drive; see real.py)
        self.track_top = {}           # track -> highest good tape block number seen on it
        self.track_cal = {}           # track -> counter reference relative to BOT (real drive), across sessions
        self.fingerprint = None       # hash of the first tape blocks: identifies the cartridge (set by export)
        self.pos_profile = []         # [[nominal position, counter - nominal]] along the tape, from the first
                                      # surveyed track (see _learn_profile)
        self.state = "new"
        self.action = None
        self.stop_flag = threading.Event()
        self.pause_flag = threading.Event()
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
        self.slip_lock = None          # reason text while a slip safety stop is active
        self.interrupted = None        # "survey" / "run_plan" - what Retry will resume
        self.db_lock = threading.Lock()
        self.alignment = {}            # "track:start" -> last alignment result for that region
        self.last_readings = []
        self.ctx = None
        self.copies = {}               # (track, addr) -> failed reads' bytes (real drive), for _check_combined
        self.qhist = {}                # (track, addr) -> [first, latest] timing quality of clean reads at offset 0
        self.survey_q = {}             # track -> median timing quality of its survey pass (condition monitor)
        self.condition = None          # the condition monitor's last warning (until acknowledged)
        self.last_quality = None       # last pass: quality now vs before on the blocks read cleanly both times
        self.first_look_result = None
        self.plan_cost = None
        self.last_pos = None           # last known head position (counts), for estimates without asking the drive
        self.coast = {}                # direction -> counts the tape runs on after a stop is asked for (learned)
        self._qmap = None              # (pass_count, data) cache for the quality layer
        self.act = {"event": "activity", "phase": "idle", "headline": "Idle", "sub": ""}
        self.motion_log = open(os.path.join(project_dir, "motion.log"), "a")
        self._load()

    # ------------------------------------------------------------------ persistence
    def _init_db(self):
        c = self.db
        c.execute("create table if not exists passes(id integer primary key, kind text, track int, direction text,"
                  " start_pos real, end_pos real, t0 real, t1 real, capture text, result text, note text)")
        c.execute("create table if not exists readings(pass_id int, track int, addr int, pos real, ok int,"
                  " bad text, source text)")
        cols = [r[1] for r in c.execute("pragma table_info(passes)")]
        if "head_offset" not in cols:
            c.execute("alter table passes add column head_offset int default 0")
        rcols = [r[1] for r in c.execute("pragma table_info(readings)")]
        if "quality" not in rcols:
            c.execute("alter table readings add column quality real default -1")
            c.execute("alter table readings add column missing int default 0")
        if "counter" not in rcols:
            c.execute("alter table readings add column counter real")
        c.execute("create index if not exists readings_block on readings(track, addr)")
        # 2027-01-01: the bytes of every failed read, so combined reads can be checked by CRC like the export does
        c.execute("create table if not exists copies(pass_id int, track int, addr int, tape_addr int, payload blob,"
                  " mask blob, alt text, crc_k int, crc_x int, source text)")
        c.execute("create index if not exists copies_block on copies(track, addr)")
        c.commit()

    def _save(self):
        meta = {"state": self.state, "cartridge": self.cart.to_dict() if self.cart else None,
                "settings": asdict(self.s), "track_done": sorted(self.track_done),
                "track_blank": sorted(self.track_blank), "plan": self.plan,
                "slip_lock": self.slip_lock, "interrupted": self.interrupted,
                "alignment": self.alignment, "spacing_learned": self.spacing_learned,
                "track_base": {str(k): v for k, v in self._track_base().items()},
                "track_top": {str(k): v for k, v in self.track_top.items()},
                "track_cal": {str(k): v for k, v in self.track_cal.items()},
                "fingerprint": self.fingerprint,
                "pos_profile": self.pos_profile,
                "condition": self.condition, "first_look": self.first_look_result, "coast": self.coast,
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
        self.slip_lock = meta.get("slip_lock")
        self.interrupted = meta.get("interrupted")
        self.alignment = meta.get("alignment", {})
        self.spacing_learned = meta.get("spacing_learned", False)
        self.track_base = {int(k): v for k, v in (meta.get("track_base") or {}).items()}
        self.track_top = {int(k): v for k, v in (meta.get("track_top") or {}).items()}
        self.track_cal = {int(k): v for k, v in (meta.get("track_cal") or {}).items()}
        self.fingerprint = meta.get("fingerprint")
        self.pos_profile = meta.get("pos_profile") or []
        self.regions = [Region(**r) for r in meta.get("regions", [])]
        self.condition = meta.get("condition")
        self.coast = meta.get("coast") or {}
        self.first_look_result = meta.get("first_look")
        self.copies = {}
        for (pid, track, addr, ta, pl, mk, alt, ck, cx, src) in self.db.execute(
                "select pass_id, track, addr, tape_addr, payload, mask, alt, crc_k, crc_x, source from copies "
                "order by rowid"):
            self.copies.setdefault((track, addr), []).append(
                {"pass": pid, "tape_addr": ta, "payload": bytes(pl), "mask": bytes(mk), "crc_kx": (ck, cx),
                 "alt": [(bytes.fromhex(p), bytes.fromhex(m)) for p, m in json.loads(alt or "[]")],
                 "source": src})
        surv = {}
        for (track, addr, ok, bad, src, q, off, kind, pid) in self.db.execute(
                "select r.track, r.addr, r.ok, r.bad, r.source, coalesce(r.quality, -1), "
                "coalesce(p.head_offset, 0), p.kind, r.pass_id from readings r left join passes p "
                "on p.id = r.pass_id order by r.rowid"):
            self._merge(track, addr, bool(ok), json.loads(bad), src)
            if ok and q >= 0 and not off:
                h = self.qhist.get((track, addr))
                if h is None:
                    self.qhist[(track, addr)] = [q, q]
                else:
                    h[1] = q
                if kind == "survey":
                    surv.setdefault(track, {}).setdefault(pid, []).append(q)
        for t, by_pass in surv.items():
            first = by_pass[min(by_pass)]
            if len(first) >= cond.Limits.min_blocks:
                self.survey_q[t] = cond.median(first)
        # the highest pass number, not the number of passes: a pass that failed before it was recorded leaves a
        # gap, and counting rows would then hand out a number already in use (2026-12-31, 1989 SAVSYS vol 1:
        # "UNIQUE constraint failed: passes.id")
        self.pass_count = self.db.execute("select coalesce(max(id), 0) from passes").fetchone()[0]
        if self.cart:
            bpt = self.cart.blocks_per_track
            self._learn_size()
            for t in sorted(self.track_done):          # missing-block marks live only in memory: redo them
                self._mark_missing(t)
            if self.cart.blocks_per_track < bpt and self.regions:
                self.build_map()
                if self.plan:
                    self.plan = []
                    self.log("the damage map changed (stray block numbers no longer count): make the re-read plan "
                             "again", "warn")
        dropped = bool(self.cart) and any([self._drop_doubtful(t) for t in sorted(self.track_done)])
        dropped = dropped or getattr(self, "far_bad_dropped", False)
        unv = [k for k, b in self.blocks.items() if b.get("src") == "unverified"]
        if unv:
            self.log(f"{len(unv)} block(s) shown before as recovered by combining reads do not pass the CRC check "
                     "the export uses: " + ", ".join(f"track {t} block {a:,}" for t, a in sorted(unv)[:8]) +
                     " - back to bad (re-read them; one clean read or more damaged reads can settle it)", "warn")
            if any(not any(r.track == t and a in r.addrs for r in self.regions) for t, a in unv):
                dropped = True
        if self.cart:
            for t in sorted(self.track_done - self.track_blank):
                if self._track_empty(t):
                    self.log(f"track {t}: no data (only noise was decoded there) - end of the recording")
                    self.track_blank.update(range(t, self.cart.tracks))
                    break
        if dropped:
            if self.regions or unv:
                self.build_map()
                if self.plan:
                    self.plan = []
                    self.log("the damage map changed (doubtful readings no longer count): make the re-read plan "
                             "again", "warn")
        # projects from before the counter column: on the real drive a reading's pos is its counter value
        for (track, addr, ctr) in self.db.execute(
                "select r.track, r.addr, coalesce(r.counter, r.pos) from readings r join passes p "
                "on r.pass_id = p.id where p.kind = 'survey' and r.ok = 1 "
                "and coalesce(r.counter, r.pos) is not null order by r.rowid"):
            self.seen_at.setdefault((track, addr), ctr)
        if self.cart and all(t in self.track_done or t in self.track_blank for t in range(self.cart.tracks)):
            # the survey can be finished outside the app (tools/redecode_pass.py --end-of-data): the map is
            # then built here. Also covers bad blocks that no region holds yet (2026-12-27: "no damaged blocks"
            # shown with 10 bad).
            covered = {(r.track, a) for r in self.regions for a in r.addrs}
            if any(b["state"] == BAD and k not in covered for k, b in self.blocks.items()):
                self.build_map()
                self.plan = []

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

    def _activity(self, phase, headline, sub="", done=None, total=None):
        """What the engine is doing right now, for the GUI's activity panel."""
        self.act = {"event": "activity", "phase": phase, "headline": headline, "sub": sub,
                    "done": done, "total": total}
        self.emit(self.act)

    def _addr_at(self, track, pos):
        c = self.cart
        if track % 2 == 0:
            a = (pos - c.lead_in) / c.counts_per_block
        else:
            a = (c.track_length - c.lead_in - pos) / c.counts_per_block - 1
        a = int(math.floor(a))
        return a if 0 <= a < c.blocks_per_track else None

    def _seen_addr(self, track, pos):
        """The block at counter position pos, in the frame where the survey saw the blocks (the inverse of
        _seen_position): what the map should show the head next to."""
        a = self._addr_at(track, pos)
        if a is None or not self.seen_at:
            return a
        sign = 1 if track % 2 == 0 else -1
        for _ in range(3):
            d = pos - self._seen_position(track, a)
            step = int(round(sign * d / self.cart.counts_per_block))
            if step == 0:
                break
            a = max(0, min(self.cart.blocks_per_track + 2000, a + step))
        return a

    def _head_detail(self, track, direction, addr):
        ctx = self.ctx or {}
        kind, r = ctx.get("kind"), ctx.get("region")
        if addr is None:
            return "Outside the recorded area (leader / end zone)"
        if kind in ("survey", "first_look"):
            return f"Reading block {addr:,}"
        if kind == "align":
            s_lo, s_hi = ctx["sample"]
            p = self.cart.block_position(track, addr)
            where = "measuring" if s_lo <= p <= s_hi else "run-up / turnaround"
            return f"Alignment at head offset {ctx['offset']:+d}: {where}, block {addr:,} (good tape before the damage)"
        if kind == "position":
            if r is not None:
                return f"Moving into position for region {r.id} - passing block {addr:,}"
            return f"Winding - passing block {addr:,}"
        if r is None:
            return f"Passing block {addr:,}"
        first, last = min(r.addrs), max(r.addrs)
        rising = direction == self.cart.direction(track)
        if first <= addr <= last:
            k = (addr - first + 1) if rising else (last - addr + 1)
            return f"Now attempting recovery of block {addr:,}  ({k} of {last - first + 1} in this region)"
        before = addr < first if rising else addr > last
        dist = (first - addr) if (before and rising) else (addr - last) if before else \
            (addr - last) if rising else (first - addr)
        if before:
            return f"Run-up: {abs(dist):,} blocks before the damaged area (block {addr:,})"
        return f"Past the damaged area, slowing gently (block {addr:,})"

    def request_stop(self):
        self.stop_flag.set()

    def _check_stop(self):
        if self.stop_flag.is_set():
            raise Stopped()

    def request_pause(self):
        """Finish the current pass, then stop before the next one (gentler than STOP)."""
        self.pause_flag.set()

    def _check_pause(self):
        if self.pause_flag.is_set():
            raise Paused()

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
        if b["state"] == RECOVERED and b.get("src") != "multipass":
            return
        if len(b["fails"]) >= 2 and len(set.intersection(*b["fails"])) <= self.s.multipass_max_shared:
            # the damaged bytes differ between reads, so combining them may work. On the real drive that is only
            # a hint: the block counts as recovered once the export's own CRC search finds exactly one answer
            # with small odds of a false match (2027-01-01, 1989 SAVSYS vol 2: blocks 22,822 and 132,101 were
            # shown "recovered, reads combined" here, and the export left both bad)
            if self._verifies():
                info = self._check_combined(track, addr)
                b["verify"] = info or "combined reads do not pass the CRC check yet"
                if info:
                    b["state"], b["src"] = RECOVERED, "multipass"
                else:
                    b["state"], b["src"] = BAD, "unverified"
            else:
                b["state"], b["src"] = RECOVERED, "multipass"
        elif b["state"] != RECOVERED:
            b["state"] = BAD

    def _verifies(self):
        if getattr(self, "_verify_cap", None) is None:
            try:
                self._verify_cap = bool(self.b.capabilities().get("verify_combined", False))
            except Exception:
                self._verify_cap = False
        return self._verify_cap

    def _check_combined(self, track, addr):
        """The export's CRC search (qicrecover.repair) over this block's stored failed reads. Returns a
        description when it finds exactly one CRC-consistent block with expected false matches <= 0.05 and a
        block type the format uses (the export's rules), else None. Reads made before 2027-01-01 kept no bytes,
        so such blocks stay bad until new reads come in (the export, which decodes every capture, decides)."""
        from types import SimpleNamespace
        from qicflux import formats as F
        from .repair import repair
        cps = self.copies.get((track, addr)) or []
        if len(cps) < 2:
            return None
        fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150, "QIC-525": F.QIC525}.get(
            self.cart.format if self.cart else "QIC-120", F.QIC120)
        objs = [SimpleNamespace(payload=c["payload"], mask=c["mask"], alt=list(c["alt"]), crc_kx=c["crc_kx"],
                                notes=[f"pass {c['pass']}"], source=c.get("source") or "flux") for c in cps]
        tape_addr = collections.Counter(c["tape_addr"] for c in cps).most_common(1)[0][0]
        try:
            r = repair(tape_addr, objs, fmt, track, 0.05, log=lambda *a: None)
        except Exception as e:                    # a check that fails leaves the block bad, never recovered
            self.log(f"track {track} block {addr}: CRC check of combined reads failed ({e})", "warn")
            return None
        if not r:
            return None
        payload, info = r
        hb = fmt.data_len
        t_new = payload[hb + 1] >> 4
        if fmt.crc_len == 2 and t_new >= 0xA:
            top = collections.Counter(o.payload[hb + 1] >> 4 for o in objs).most_common(1)[0][0]
            if not (top >= 0xA and t_new in (0, 1)):
                return None
        return info

    # ------------------------------------------------------------------ actions
    def setup(self, write_protected: bool):
        if not write_protected:
            raise Interlock("confirm the cartridge is write-protected (SAFE) first")
        with self.lock:
            self._set_state("setup", "opening drive")
            info = self.b.open()
            self.log("drive: " + ", ".join(f"{k}: {v}" for k, v in info.items()))
            self._set_state("setup", "priming (one-block SCSI read, rewind)")
            note = self.b.prime()          # also makes the drive identify the cartridge
            if note:
                self.log(note)
            cart = self.b.cartridge()
            if self.cart and (cart.format, cart.tracks) != (self.cart.format, self.cart.tracks):
                self._set_state("new", None)
                raise Interlock(f"this project is for a {self.cart.format} cartridge with {self.cart.tracks} "
                                f"tracks, but the drive reports {cart.format} with {cart.tracks}: wrong cartridge, "
                                "or start a new project")
            if self.cart:
                self.log("resuming the project with the cartridge in the drive (same format and track count - "
                         "make sure it is the same cartridge)")
                # keep what the project learned from this tape (2026-12-27: a resumed project fell back to the
                # 16,000-block / 44,600-count estimates, so track 1's block positions were ~3,800 counts off)
                for f in ("blocks_per_track", "track_length", "counts_per_block"):
                    setattr(cart, f, max(getattr(cart, f), getattr(self.cart, f)) if f != "counts_per_block"
                            else (getattr(self.cart, f) if self.spacing_learned else getattr(cart, f)))
            self.cart = cart
            if hasattr(self.b, "track_base"):          # the real drive numbers blocks across tracks
                self.b.track_base.update(self.track_base)
                self.b.track_top.update(self.track_top)
            if hasattr(self.b, "set_track_cal") and self.track_cal:
                self.b.set_track_cal(self.track_cal)
            if hasattr(self.b, "learned"):
                self.b.learned = self.cart                # it works from what was learned about this tape
            self.drive_ready = True
            self.log(f"cartridge: {self.cart.format}, {self.cart.tracks} tracks, "
                     f"track length {self.cart.track_length} counts")
            self._set_state("ready")
            return {"cartridge": self.cart.to_dict(), "info": info}

    def _check_slip_lock(self):
        if self.slip_lock:
            raise Interlock("tape-slip safety stop is active: take up the slack with the jog buttons, then use "
                            "Retry")

    def _interlocked(self, what, e):
        """Common handling of a safety stop (what = the action Retry resumes, None for manual actions)."""
        if what is not None:
            self.interrupted = what
        msg = str(e)
        if "slip" in msg:
            self.slip_lock = msg
            sub = (msg + ". The tape is probably loose in the cartridge. Use the slow jog buttons to take up "
                   "the slack, then Retry.")
        else:
            sub = msg + ". Check the analyzer, then Retry."
        self.log(f"safety stop: {msg}", "error")
        self._set_state("paused", msg)
        self._activity("interlock", "Safety stop", sub)

    def survey(self, tracks: Optional[List[int]] = None):
        """One non-stop pass per track, in the track's own direction, end to end."""
        self._need_cart()
        self._check_slip_lock()
        self._check_condition()
        self.stop_flag.clear()
        self.pause_flag.clear()
        self.interrupted = None
        todo = tracks if tracks is not None else [t for t in range(self.cart.tracks)
                                                  if t not in self.track_done and t not in self.track_blank]
        try:
            for t in todo:
                self._check_stop()
                self._check_pause()
                self._set_state("surveying", f"track {t}")
                d = self.cart.direction(t)
                self._activity("survey", f"Survey pass - track {t}",
                               f"One continuous pass {d}, no stops and no drive retries",
                               done=len(self.track_done), total=self.cart.tracks)
                start_end = -120.0 if d == FORWARD else float(self.cart.track_length - 100)
                if abs(self.b.position() - start_end) > 2 * self.s.end_zone_counts:
                    back = REVERSE if d == FORWARD else FORWARD
                    self.ctx = {"kind": "position"}
                    self._pass("position", t, back, None, None, reason=f"wind to the start of track {t}")
                self.ctx = {"kind": "survey"}
                n = self._pass("survey", t, d, start=None, end=None, reason=f"survey track {t}")
                self._learn_size()
                self._mark_missing(t)
                self._drop_doubtful(t)
                if n and self._track_empty(t):
                    self.log(f"track {t}: {n} reading(s), none of them a real block - treated as no data")
                    n = 0
                self.track_done.add(t)
                snap = self._snapshot()
                bad = sum(1 for (tr, a), st in snap.items() if tr == t and st == BAD)
                self.emit({"event": "results", "items": [{
                    "kind": "track", "track": t, "blocks": n, "bad": bad,
                    "text": (f"Track {t}: no data - end of the recording" if n == 0 else
                             f"Track {t}: {n:,} blocks read, " + (f"{bad} bad" if bad else "all good"))}]})
                if n == 0:
                    self.track_blank.add(t)
                    self.log(f"track {t}: no data - end of recorded data")
                    for rest in range(t + 1, self.cart.tracks):
                        self.track_blank.add(rest)
                    break
            self.build_map()
            self._set_state("surveyed")
            s = self.summary()
            self._activity("done", "Survey complete",
                           f"{s['blocks']['bad']:,} bad blocks in {s['regions']} damaged regions")
        except Paused:
            self.log("survey paused between tracks")
            self.interrupted = "survey"
            self._set_state("paused")
            self._pause_note("Paused between tracks. Continue the survey when ready.")
        except Stopped:
            self.log("survey stopped by user", "warn")
            self.interrupted = "survey"
            self._set_state("paused")
            self._activity("stopped", "Stopped", "Tape stopped. Start the survey again to continue.")
        except Interlock as e:
            self._interlocked("survey", e)
        return self.summary()

    def _mark_missing(self, track):
        """Blocks never seen at all - a header too damaged to decode, or tape that passed the head while the
        capture was down - leave no reading. Every block number missing between the lowest and highest good
        block of the track is marked bad ("missing"), so it gets a region and is re-read. Only good reads
        set the range: their block numbers are CRC-checked."""
        n = 0
        with self.blocks_lock:
            good = [a for (t, a), b in self.blocks.items() if t == track and b["state"] in (GOOD, RECOVERED)]
            if len(good) < 2:
                return 0
            for a in range(min(good), max(good)):
                b = self.blocks.get((track, a))
                if b is None or b["state"] == UNREAD:
                    self.blocks[(track, a)] = {"state": BAD, "reads": 0, "fails": [set(range(16))],
                                               "src": "missing"}
                    n += 1
        if n:
            self.log(f"track {track}: {n} block(s) never read (missing between good blocks) - marked bad", "warn")
        return n

    def _track_empty(self, track):
        """No good and no damaged block on the track: blank, whatever noise the decoder picked up there."""
        with self.blocks_lock:
            return not any(t == track and b["state"] in (GOOD, RECOVERED, BAD) for (t, a), b in self.blocks.items())

    def _drop_doubtful(self, track):
        """A CRC-failed reading carries an unchecked block number. One that lies outside the track's range of
        good block numbers, was read only once, and has no failed neighbour within two blocks is most likely
        not a block at all: on 2026-12-27 a "block 0" (quality 0) decoded once near BOT, and a later pass over
        that stretch found nothing, so re-reads could never recover it. It goes back to unread; the reading
        stays in the database, and a second failed reading of that number makes it count again. A damaged
        stretch at either end of a track leaves several adjacent failures, so it still counts."""
        with self.blocks_lock:
            good = [a for (t, a), b in self.blocks.items() if t == track and b["state"] in (GOOD, RECOVERED)]
            # no good block at all (2026-12-29, SAVSYS volume 2: the recording ended part-way along track 0, and
            # one garbled "block" on blank track 1 became a damaged region): every number is outside the range
            lo, hi = (min(good), max(good)) if good else (0, -1)
            failed = {a for (t, a), b in self.blocks.items() if t == track and b["state"] == BAD}
            drop = [a for a in sorted(failed) if (a < lo or a > hi) and self.blocks[(track, a)]["reads"] == 1
                    and self.blocks[(track, a)].get("src") != "missing"
                    and not any(a + d in failed for d in (-2, -1, 1, 2))]
            for a in drop:
                self.blocks[(track, a)]["state"] = UNREAD
                self.blocks[(track, a)]["doubtful"] = True
        if drop:
            where = f"outside the track's good blocks {lo}..{hi}" if hi >= lo else "on a track with no good blocks"
            self.log(f"track {track}: not counted as damage - failed reading(s) with block number(s) "
                     f"{', '.join(map(str, drop))} {where}, seen once, no damaged neighbours (most likely not a "
                     "real block)", "warn")
        return drop

    def _track_base(self):
        tb = dict(self.track_base)
        tb.update(getattr(self.b, "track_base", None) or {})
        self.track_base = tb
        tt = dict(self.track_top)
        for k, v in (getattr(self.b, "track_top", None) or {}).items():
            tt[k] = max(v, tt.get(k, v))
        self.track_top = tt
        return tb

    WILD_GAP = 1024        # good blocks this far beyond the rest of their track ...
    WILD_MAX = 3           # ... and no more of them than this: not real (see _trim_wild)

    def _trim_wild(self):
        """A "good" block whose number lies far beyond every other good block of its track is not a real block:
        on 2026-12-28 a re-read of SAVSYS volume 1 track 13 (timing quality 12) produced one at track position
        ~49,269 on a track of ~17,760. It grew blocks_per_track to 49,270 and, after a restart, _mark_missing
        filled the gap with 31,000 "missing" bad blocks (and the map, plan and GUI with them). Per track, good
        block numbers separated from the main body by more than WILD_GAP, in groups of at most WILD_MAX, go back
        to unread (flagged doubtful; the readings stay in the database), and "missing" marks outside the
        remaining range are removed. Returns {track: [numbers]}."""
        out = {}
        with self.blocks_lock:
            by = {}
            for (t, a), b in self.blocks.items():
                if b["state"] in (GOOD, RECOVERED):
                    by.setdefault(t, []).append(a)
            for t, good in by.items():
                good.sort()
                groups, cur = [], [good[0]]
                for a in good[1:]:
                    if a - cur[-1] > self.WILD_GAP:
                        groups.append(cur)
                        cur = []
                    cur.append(a)
                groups.append(cur)
                main = max(groups, key=len)
                # 2027-01-01 (1989 SAVSYS vol 2): damaged blocks whose number lies far outside the track's good
                # blocks (48,280 on track 1 and 22,055 on track 7, with 17,414 blocks per track) are reads whose
                # block number was damaged: no such block exists, re-reads aimed at them never pass over them
                # ("passed over 0x"), and the map pinned them to the tape's ends. Not counted either.
                lo_m, hi_m = min(main), max(main)
                far = [k for k, b in self.blocks.items() if k[0] == t and b["state"] == BAD and b.get("src") != "missing"
                       and (k[1] > hi_m + self.WILD_GAP or k[1] < lo_m - self.WILD_GAP)]
                for k in far:
                    b = self.blocks[k]
                    b["state"], b["doubtful"] = UNREAD, True
                if far:
                    out.setdefault(("bad", t), []).extend(a for _, a in far)
                    self.far_bad_dropped = True
                if len(groups) < 2:
                    continue
                wild = [a for g in groups if g is not main and len(g) <= self.WILD_MAX for a in g]
                if not wild:
                    continue
                keep = [a for g in groups if not (g is not main and len(g) <= self.WILD_MAX) for a in g]
                lo, hi = min(keep), max(keep)
                for a in wild:
                    b = self.blocks[(t, a)]
                    b["state"], b["doubtful"] = UNREAD, True
                for k in [k for k, b in self.blocks.items() if k[0] == t and b.get("src") == "missing"
                          and b["state"] == BAD and not lo <= k[1] <= hi]:
                    del self.blocks[k]
                out[t] = wild
                base = (self.track_base or {}).get(t)
                if base is not None:          # the track's highest tape number: back to the real top
                    for tops in (self.track_top, getattr(self.b, "track_top", None)):
                        if isinstance(tops, dict) and t in tops:
                            tops[t] = base + hi
        for key, wild in sorted(out.items(), key=lambda kv: str(kv[0])):
            if isinstance(key, tuple):
                self.log(f"track {key[1]}: damaged block number(s) {', '.join(f'{a:,}' for a in sorted(wild))} lie "
                         "far outside the track's blocks - not counted (the block number itself was misread; the "
                         "reads stay in the database)", "warn")
            else:
                self.log(f"track {key}: good block number(s) {', '.join(map(str, wild))} lie far beyond the rest of "
                         "the track - not counted (most likely a false CRC match)", "warn")
        return {k: v for k, v in out.items() if not isinstance(k, tuple)}

    def _learn_size(self, ended_at_eot=None):
        """blocks_per_track and track_length start as estimates. Grow them to what the tape shows: the highest
        good block number seen, and where the drive itself stopped at EOT on a forward track (2026-12-27: a
        QIC-120 cartridge with over 16,000 blocks per track and EOT at ~48,200 counts, vs 44,600 estimated).
        Stray good blocks far beyond their track do not count (_trim_wild), and a size grown from one is put
        back."""
        c = self.cart
        changed = []
        trimmed = self._trim_wild()
        with self.blocks_lock:
            top = max((a for (t, a), b in self.blocks.items() if b["state"] in (GOOD, RECOVERED)), default=-1)
        if top + 1 > c.blocks_per_track:
            c.blocks_per_track = top + 1
            changed.append(f"{top + 1} blocks per track")
        elif trimmed and top >= 0 and c.blocks_per_track > top + 1 + self.WILD_GAP:
            # grown from a stray block: back to the highest real one (it grows again as more of the tape is read)
            c.blocks_per_track = top + 1
            changed.append(f"{top + 1} blocks per track (put back: it had grown from a stray block number)")
        if ended_at_eot and ended_at_eot > c.track_length:
            c.track_length = int(round(ended_at_eot))
            changed.append(f"track length {c.track_length} counts")
        if changed:
            self.log("cartridge size from the tape itself: " + ", ".join(changed))
            self._save()
        return changed

    def build_map(self):
        """Group bad blocks into regions per track."""
        self._trim_wild()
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

    def _seen_position(self, t, a):
        """Where block a of track t passes the head, by the counter: interpolated from the nearest blocks the
        survey saw on each side (seen_at), else the nominal layout. On 2026-12-27 the nominal position of a
        bad block was ~550 counts from where the survey actually saw its neighbours - more than a re-read's
        run-up, so the re-read could miss the block."""
        lo = hi = None
        for d in range(1, 200):
            if lo is None and (t, a - d) in self.seen_at:
                lo = (a - d, self.seen_at[(t, a - d)])
            if hi is None and (t, a + d) in self.seen_at:
                hi = (a + d, self.seen_at[(t, a + d)])
            if lo and hi:
                break
        if lo and hi:
            return lo[1] + (hi[1] - lo[1]) * (a - lo[0]) / (hi[0] - lo[0])
        nom = self._layout(t, a)
        if lo or hi:
            n = lo or hi
            return n[1] + nom - self._layout(t, n[0])
        return nom

    def _region(self, t, addrs, idx, old):
        ps = [self._seen_position(t, a) for a in addrs]
        start, end = min(ps), max(ps) + self.cart.counts_per_block
        prev = [o for o in old if o.track == t and o.end >= start and o.start <= end]
        passes = max([o.passes for o in prev] or [0])
        wear = max([o.wear for o in prev] or [self._wear_over(t, start, end)])
        unrec = sum(1 for a in addrs if self.blocks[(t, a)]["state"] == BAD)
        return Region(idx, t, start, end, addrs, unrec, passes, self.s.wear_budget, wear)

    def _wear_over(self, track, start, end):
        """Passes recorded so far whose travel covered this stretch of the track."""
        n = 0
        with self.db_lock:
            rows = self.db.execute("select start_pos, end_pos from passes where track=?", (track,)).fetchall()
        for (p0, p1) in rows:
            if p0 is not None and p1 is not None and min(p0, p1) <= start and max(p0, p1) >= end:
                n += 1
        return n

    def _track_costs(self, t, regs):
        """Tape travel (counts) and motor starts of one round of re-reads on track t: region by region versus
        one whole-track pass. A region pass runs up before the region and carries on past it, and with reads
        only in the track's own direction each one also needs a positioning pass back; a whole-track pass reads
        end to end and needs at most one pass back to the track's start."""
        L = self.cart.track_length
        back = 1 if self.b.capabilities().get("read_against_direction", True) else 2
        reg = sum(((r.end - r.start) + 2 * self.s.reread_runup_counts + self.s.reread_margin_counts) * back
                  for r in regs)
        return {"regions_travel": reg, "regions_starts": 2 * len(regs), "track_travel": 2 * L, "track_starts": 2}

    def _whole_track_choice(self, t, regs):
        """'track' or 'regions' for track t, and why."""
        forced = {int(x) for x in self.s.whole_track_tracks.replace(" ", "").split(",") if x.strip().isdigit()}
        if t in forced:
            return "track", "chosen for this track"
        mode = self.s.whole_track
        if mode == "always":
            return "track", "whole-track re-reads chosen for every damaged track"
        if mode == "never":
            return "regions", "region re-reads chosen"
        c = self._track_costs(t, regs)
        if len(regs) >= self.s.whole_track_min_regions:
            return "track", f"{len(regs)} damaged regions"
        if c["regions_travel"] >= self.s.whole_track_travel_frac * c["track_travel"]:
            return "track", (f"region passes would travel {c['regions_travel'] / c['track_travel']:.0%} of a "
                             "whole pass")
        return "regions", f"{len(regs)} region(s), {c['regions_travel'] / c['track_travel']:.0%} of a whole pass"

    def make_plan(self, budget: Optional[int] = None, extra: Optional[int] = None):
        """Gentle re-read steps. A track whose damage is spread out (many regions, or region passes that would
        cover most of the track anyway) gets whole-track passes in its own direction instead: one continuous
        read of every region at once with two motor starts, rather than a start, stop and pass back per region
        (2026-12-28: SAVSYS volume 1, track 13, 597 bad blocks along the whole track). Other tracks: region by
        region, alternating direction where the drive can read against it.

        extra: re-plan from where the work stands (e.g. after manual reads): every damaged region gets this many
        more attempts on top of those it has already had, whatever its budget was."""
        self._need_cart()
        if budget is not None:
            self.s.wear_budget = budget
        self.build_map()
        offsets = self.offset_sequence()
        whole = {}
        by_track = {}
        for r in self.regions:
            r.budget = r.passes + int(extra) if extra is not None else self.s.wear_budget
            if r.budget - r.passes > 0 and r.unrecovered > 0:
                by_track.setdefault(r.track, []).append(r)
        for t, regs in sorted(by_track.items()):
            how, why = self._whole_track_choice(t, regs)
            if how == "track":
                whole[t] = (regs, why)
        rounds = max([max(r.budget - r.passes for r in regs) for regs, _ in whole.values()] or [0])
        L = self.cart.track_length
        steps = []          # (attempt round, priority, track, start, step)
        for k in range(rounds):
            for t, (regs, why) in sorted(whole.items()):
                if any(r.budget - r.passes > k for r in regs):
                    steps.append((k, 1, t, 0.0, {
                        "kind": "track", "region": None, "regions": [r.id for r in regs], "track": t,
                        "direction": self.cart.direction(t), "offset": 0, "start": 0.0, "end": float(L),
                        "why": why, "status": "pending"}))
        with self.blocks_lock:
            unseen = {r.id: sum(1 for a in r.addrs if self.blocks.get((r.track, a), {}).get("src") == "missing")
                      for r in self.regions}
        for r in self.regions:
            if r.track in whole:
                continue
            left = r.budget - r.passes
            # blocks never seen at all (e.g. where the capture dropped out) are probably intact: read them first
            prio = 0 if unseen.get(r.id, 0) * 2 >= len(r.addrs) else 1
            for k in range(max(0, left)):
                n = r.passes + k                                    # attempt index for this region
                d = REVERSE if (n % 2 == 0) == (self.cart.direction(r.track) == FORWARD) else FORWARD
                if not self.b.capabilities().get("read_against_direction", True):
                    d = self.cart.direction(r.track)
                steps.append((k, prio, r.track, r.start, {
                    "kind": "region", "region": r.id, "track": r.track, "direction": d,
                    "offset": offsets[n % len(offsets)], "start": r.start, "end": r.end, "status": "pending"}))
        # 2026-12-29 (SAVSYS volume 1): all whole-track rounds came before any region step, the tape gave out in
        # round 2, and a 302-block stretch on track 6 that was simply never captured (an analyzer dropout in the
        # survey) was never re-read. Now: round by round (every region's first attempt before any second one),
        # never-seen stretches first in each round, then by track and position.
        steps.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        classic = [st for *_, st in steps]
        plan = classic if self.s.plan_order != "sweep" else self._sweep_plan(steps)
        c0 = self._plan_cost(classic)
        c1 = self._plan_cost(plan) if plan is not classic else c0
        self.plan_cost = {"feet": c1["feet"], "starts": c1["starts"], "passes": len(plan),
                          "track_order": {**c0, "passes": len(classic)}}
        if plan is not classic:
            self.log(f"plan: {len(plan)} passes in sweep order, about {c1['feet']:,} ft of travel and {c1['starts']} "
                     f"motor starts (region by region: {len(classic)} passes, {c0['feet']:,} ft, {c0['starts']} "
                     "starts)")
        for t, (regs, why) in sorted(whole.items()):
            self.log(f"plan: track {t} re-read in whole passes ({why}; {sum(len(r.addrs) for r in regs)} bad blocks "
                     f"in {len(regs)} regions)")
        self.plan = plan
        self._set_state("planned")
        return plan

    def _sweep_plan(self, steps):
        """Reorder and merge the plan's steps to save tape travel and motor starts (2027-01-01), without
        changing what is read or how often: still round by round, never-seen stretches first in each round.

        Within a round, regions on the same track read with the same head offset and closer together than
        merge_gap_counts become one pass (a span). Then the steps go in elevator order: whole-track passes
        alternating direction, then the forward tracks' regions in position order from BOT to EOT, then the
        reverse tracks' regions from EOT to BOT (or the other way round, whichever end the head is nearer) - so
        each read starts where the last one ended, with no trip back."""
        groups = {}
        for k, prio, t, start, st in steps:
            groups.setdefault((k, prio), []).append(st)
        plan, head_at_bot = [], True
        for key in sorted(groups):
            items = groups[key]
            whole = [st for st in items if st["kind"] == "track"]
            regs = sorted((st for st in items if st["kind"] == "region"),
                          key=lambda st: (st["track"], st.get("offset", 0), st["direction"], st["start"]))
            merged = []
            for st in regs:
                last = merged[-1] if merged else None
                if last and last["track"] == st["track"] and last.get("offset", 0) == st.get("offset", 0) and \
                        last["direction"] == st["direction"] and st["start"] - last["end"] < self.s.merge_gap_counts:
                    if last["kind"] == "region":
                        last = dict(last, kind="span", regions=[last["region"]], region=None)
                        merged[-1] = last
                    last["regions"].append(st["region"])
                    last["end"] = max(last["end"], st["end"])
                else:
                    merged.append(dict(st))
            fw = [st for st in whole if st["direction"] == FORWARD]
            rv = [st for st in whole if st["direction"] == REVERSE]
            while fw or rv:                         # whole passes: BOT->EOT, EOT->BOT, ...
                nxt = (fw if head_at_bot else rv) or (rv if head_at_bot else fw)
                st = nxt.pop(0)
                plan.append(st)
                head_at_bot = st["direction"] == REVERSE
            fwd = sorted((st for st in merged if st["direction"] == FORWARD), key=lambda st: st["start"])
            rev = sorted((st for st in merged if st["direction"] == REVERSE), key=lambda st: -st["end"])
            for part in ((fwd, rev) if head_at_bot else (rev, fwd)):
                plan += part
                if part:
                    head_at_bot = part[-1]["direction"] == REVERSE
        return plan

    def _plan_cost(self, plan, pos=-120.0):
        """Tape travel (feet) and motor starts of a plan, moving as run_plan would (no approach when the head is
        already before a read in its direction)."""
        L = self.cart.track_length
        travel, starts = 0.0, 0
        for st in plan:
            d = st["direction"]
            if st["kind"] == "track":
                stage, finish = (-120.0, float(L)) if d == FORWARD else (float(L - 100), -120.0)
                near = 2 * self.s.end_zone_counts
            else:
                lo = max(self.s.end_zone_counts, st["start"] - self.s.reread_runup_counts)
                hi = min(L - self.s.end_zone_counts, st["end"] + self.s.reread_runup_counts)
                stage, finish = ((lo, hi + self.s.reread_margin_counts) if d == FORWARD
                                 else (hi, lo - self.s.reread_margin_counts))
                near = self.cart.counts_per_block * 4
            if abs(pos - stage) > near and not self._on_the_way(pos, stage, d):
                travel += abs(stage - pos)
                starts += 1
                pos = stage
            travel += abs(finish - pos)
            starts += 1
            pos = finish
        return {"feet": round(travel * INCH_PER_COUNT / 12), "starts": starts}

    def offset_sequence(self):
        """Head offsets (in head steps) for successive re-read attempts: centre first, then either side."""
        offs = offset_choices(self.b.capabilities())
        if not self.s.vary_head_offset or len(offs) < 2:
            return [0]
        return sorted(offs, key=lambda o: (abs(o), -o))          # 0, +a, -a, +b, -b

    def run_plan(self):
        self._need_cart()
        self._check_slip_lock()
        self._check_condition()
        self.stop_flag.clear()
        self.pause_flag.clear()
        self.interrupted = None
        try:
            for i, step in enumerate(self.plan):
                self._check_stop()
                if step["status"] == "pending":
                    self._check_pause()
                if step["status"] != "pending":
                    continue
                if step.get("kind") == "track":
                    regs = [r for r in (self._region_by_id(x) for x in step["regions"]) if r is not None]
                    live = [r for r in regs if self._unrecovered(r) > 0 and r.passes < r.budget]
                    if not live:
                        step["status"] = "skipped (recovered)" if all(self._unrecovered(r) == 0 for r in regs) \
                            else "skipped (wear budget used)"
                        continue
                    t = step["track"]
                    self._set_state("rereading", f"step {i + 1}/{len(self.plan)}: whole track {t}")
                    self._activity("reread", f"Track {t}: whole-track re-read",
                                   f"{sum(self._unrecovered(r) for r in live):,} bad blocks in {len(live)} regions, "
                                   f"one continuous pass {step['direction']} ({step.get('why', '')})",
                                   done=i + 1, total=len(self.plan))
                    self._reread_track(t, live, step["direction"])
                    step["status"] = "done"
                    self._save()
                    continue
                if step.get("kind") == "span":
                    regs = [r for r in (self._region_by_id(x) for x in step["regions"]) if r is not None]
                    live = [r for r in regs if self._unrecovered(r) > 0 and r.passes < r.budget]
                    if not live:
                        step["status"] = "skipped (recovered)" if all(self._unrecovered(r) == 0 for r in regs) \
                            else "skipped (wear budget used)"
                        continue
                    t, off = step["track"], step.get("offset", 0)
                    self._set_state("rereading", f"step {i + 1}/{len(self.plan)}: {len(live)} regions on track {t}")
                    self._activity("reread", f"Track {t}: {len(live)} regions in one pass",
                                   f"{sum(self._unrecovered(r) for r in live):,} bad blocks, reading {step['direction']}"
                                   ", head " + (f"offset {off:+d}" if off else "on track centre"),
                                   done=i + 1, total=len(self.plan))
                    self._read_span(t, live, step["direction"], off)
                    step["status"] = "done"
                    self._save()
                    continue
                r = self._region_by_id(step["region"])
                if r is None or self._unrecovered(r) == 0:
                    step["status"] = "skipped (recovered)"
                    continue
                if r.passes >= r.budget:
                    step["status"] = "skipped (wear budget used)"
                    continue
                self._set_state("rereading", f"step {i + 1}/{len(self.plan)}: region {r.id} on track {r.track}")
                off = step.get("offset", 0)
                self._activity("reread",
                               f"Region {r.id}, track {r.track}: attempt {r.passes + 1} of {r.budget}",
                               f"Blocks {min(r.addrs):,}-{max(r.addrs):,}, {self._unrecovered(r)} still bad. "
                               f"Reading {step['direction']}, head " +
                               (f"offset {off:+d} step{'s' if abs(off) > 1 else ''}" if off else "on track centre"),
                               done=i + 1, total=len(self.plan))
                self._reread(r, step["direction"], attempt=r.passes + 1, offset=off)
                step["status"] = "done"
                self._save()
            self.build_map()
            self._set_state("reread-done")
            s = self.summary()
            self._activity("done", "Re-reads complete",
                           f"{s['blocks']['recovered']:,} blocks recovered, {s['blocks']['bad']:,} still bad",
                           done=len(self.plan), total=len(self.plan))
        except Paused:
            self.log("re-reads paused between passes")
            self.interrupted = "run_plan"
            self._set_state("paused")
            self._pause_note("Paused between passes. Run plan to continue where it left off.")
        except Stopped:
            self.log("re-read stopped by user", "warn")
            self.interrupted = "run_plan"
            self._set_state("paused")
            self._activity("stopped", "Stopped", "Tape stopped. Run plan again to continue where it left off.")
        except Interlock as e:
            self._interlocked("run_plan", e)
        return self.summary()

    # ------------------------------------------------------------------ manual control
    def move_to(self, track: int, addr: int):
        """Wind the tape so that block `addr` of `track` is at the head, and stop (2026-12-31: to take the
        cartridge out and look at, or clean, a damaged spot - with the cartridge out that stretch is at the
        front opening, where the head touches the tape). One smooth move with the capture running; where the
        block really is comes from where the survey saw its neighbours."""
        self._need_cart()
        self._check_slip_lock()
        t, a = int(track), int(addr)
        if not 0 <= t < self.cart.tracks:
            raise Interlock(f"no track {t}")
        target = self._seen_position(t, a)
        L = self.cart.track_length
        target = max(self.s.end_zone_counts, min(L - self.s.end_zone_counts, target))
        self.stop_flag.clear()
        here = self.b.position()
        if abs(here - target) <= self.cart.counts_per_block * 2:
            self._activity("done", f"Block {a:,} of track {t} is already at the head", "The tape was not moved.")
            return {"position": here, "target": target, "summary": self.summary()}
        d = FORWARD if target > here else REVERSE
        try:
            self._set_state("positioning", f"to block {a:,} of track {t}")
            self._activity("position", f"Moving block {a:,} of track {t} to the head",
                           f"One smooth move {d}, capture running")
            for attempt in range(2):
                self._approach(t, target, f"move block {a:,} of track {t} to the head")
                p = self.b.position()
                if abs(p - target) * INCH_PER_COUNT <= 12:
                    break
                self.log(f"move to block {a:,}: {abs(p - target) * INCH_PER_COUNT:.0f} in off - one more approach")
        except Stopped:
            self._activity("stopped", "Stopped", "Tape stopped.")
            self._set_state("ready")
            return {"stopped": True, "summary": self.summary()}
        except Interlock as e:
            self._interlocked(None, e)
            self._set_state("ready")
            return {"error": str(e), "summary": self.summary()}
        p = self.b.position()
        off = (p - target) * INCH_PER_COUNT
        self.log(f"moved to block {a:,} of track {t}: counter {p:.0f}, aimed at {target:.0f} "
                 f"({off:+.1f} in after the coast)")
        self._set_state("ready")
        self._activity("done", f"Block {a:,} of track {t} is at the head",
                       f"Stopped {abs(off):.1f} in from it, on the {'EOT' if off > 0 else 'BOT'} side, after "
                       "the coast. With the cartridge out, this stretch is at the front opening, where the head "
                       "touches the tape. The drive rewinds the cartridge when it goes back in: run Setup again "
                       "after that.")
        return {"position": p, "target": target, "summary": self.summary()}

    def _approach(self, t, target, reason):
        """Get the head to `target` as closely as the drive allows. A move shorter than the drive's stopping
        distance overshoots by most of that distance whatever the target, so when the target is that close the
        tape first backs off far enough to come at it at full speed (2027-01-01, SLR5: stops ~420 counts =
        65 in after the stop is asked for; a 119-count move ran 594)."""
        L = self.cart.track_length
        here = self.b.position()
        d = FORWARD if target > here else REVERSE
        room = 3 * max(150.0, self.coast.get(d, 0.0))
        if abs(target - here) < room:
            back = target - room if d == FORWARD else target + room
            back = max(self.s.end_zone_counts, min(L - self.s.end_zone_counts, back))
            if abs(back - here) > self.cart.counts_per_block * 2:
                self.ctx = {"kind": "position"}
                self._pass("position", t, REVERSE if d == FORWARD else FORWARD, None, back,
                           reason=f"back off to come at the target at full speed ({reason})")
            here = self.b.position()
            d = FORWARD if target > here else REVERSE
        self.ctx = {"kind": "position"}
        self._pass("position", t, d, None, target, reason=reason)

    def jog(self, direction: str, seconds: float = 0.5):
        """Short manual motion, slow if the drive can, e.g. to take up slack after a slip safety stop.
        The capture runs during the jog too (nothing moves without it); jog captures are kept, not decoded."""
        self._need_cart()
        caps = self.b.capabilities()
        if not caps.get("jog"):
            raise Interlock("this drive backend has no manual jog")
        if direction not in (FORWARD, REVERSE):
            raise Interlock("direction must be forward or reverse")
        seconds = max(0.1, min(self.s.jog_max_s, float(seconds)))
        with self.lock:
            track = self.b.track()
            cap = os.path.join(self.dir, "passes", f"jog_{time.strftime('%Y%m%d-%H%M%S')}_{direction}.cap")
            self.b.start_capture(cap)
            if not self.b.capture_alive():
                raise Interlock("capture is not running - tape not moved")
            p0 = self.b.position()
            speed = "slow" if caps.get("slow_jog") else "normal speed"
            self._motion("jog", direction=direction, seconds=seconds, pos=p0, speed=speed)
            self._activity("manual", f"Manual jog {direction}", f"{seconds:g} s at {speed}")
            try:
                self.b.jog(direction, seconds)
                if getattr(self.b, "ended", None):
                    ended = self.b.ended
            finally:
                self.b.stop()
                p1 = self.b.position()
                self.b.stop_capture()
                self.last_motion_end = self.b.now()
                self.last_direction = direction
                self._motion("stop", pos=p1, why="jog done")
                self.emit({"event": "head", "track": track, "pos": p1, "direction": None,
                           "addr": self._seen_addr(track, p1)})
        moved = p1 - p0
        if abs(moved) < 1:
            self.log("jog: the tape did not move - probably at the end of the tape; try the other direction",
                     "warn")
        self.log(f"jog {direction} {seconds:g} s ({speed}): counter moved {moved:+.0f}, now at {p1:.0f}")
        self._activity("manual", "Manual control", f"Jogged {direction} {seconds:g} s; counter now {p1:,.0f}. "
                       + ("When the slack is taken up, press Retry." if self.slip_lock else ""))
        return {"moved": moved, "position": p1}

    def retry(self, rezero: Optional[bool] = None):
        """Clear a safety stop and resume what was interrupted. With rezero, first wind back to BOT on the
        current track so the position counter is re-referenced (it reads -120 at BOT). By default only after
        a tape slip: after other stops (e.g. the capture died) the counter is still right, and the wind to
        BOT and back would only add wear."""
        self._need_cart()
        self._check_condition()
        if rezero is None:
            rezero = bool(self.slip_lock)
        what = self.interrupted
        if what not in ("survey", "run_plan") and not self.slip_lock:
            raise Interlock("nothing to retry")
        if what not in ("survey", "run_plan"):
            what = None                    # a manual action was stopped: just clear the safety stop
        self.slip_lock = None
        self.stop_flag.clear()
        self.log((f"retry: resuming {what}" if what else "retry: safety stop cleared")
                 + (" after re-zeroing at BOT" if rezero else ""))
        if rezero:
            try:
                t = self.b.track()
                self.ctx = {"kind": "position"}
                self._activity("position", "Re-zeroing the position counter",
                               "Winding back to the start of the tape (BOT) on the current track")
                self._pass("position", t, REVERSE, None, None, reason="re-zero counter at BOT")
            except Stopped:
                self.interrupted = what
                self._set_state("paused")
                self._activity("stopped", "Stopped", "Tape stopped during re-zero.")
                return self.summary()
            except Interlock as e:
                self._interlocked(what, e)
                return self.summary()
        if what is None:
            self._save()
            self._activity("done", "Safety stop cleared", "Manual recovery can continue.")
            return self.summary()
        return getattr(self, what)()

    def block_info(self, track: int, addr: int, addr_to: Optional[int] = None):
        """Read history of one block (or the worst block of a small range) for the map tooltip."""
        a0, a1 = sorted((int(addr), int(addr if addr_to is None else addr_to)))
        snap = self._snapshot()
        rank = {BAD: 4, RECOVERED: 3, GOOD: 2, UNREAD: 1}
        counts = {}
        best, best_rank = a0, -1
        for a in range(a0, a1 + 1):
            st = snap.get((track, a), UNREAD)
            counts[STATE_NAMES[st]] = counts.get(STATE_NAMES[st], 0) + 1
            if rank.get(st, 0) > best_rank:
                best, best_rank = a, rank.get(st, 0)
        with self.blocks_lock:
            b = self.blocks.get((track, best))
            state = STATE_NAMES[b["state"]] if b else ("blank" if track in self.track_blank else "unread")
            src = b.get("src") if b else None
            missing = len(set.intersection(*b["fails"])) if b and b["fails"] and b["state"] == BAD else 0
        with self.db_lock:
            rows = self.db.execute(
                "select r.pass_id, p.kind, p.direction, coalesce(p.head_offset, 0), r.ok, r.bad, r.source, "
                "coalesce(r.quality, -1), coalesce(r.missing, 0) "
                "from readings r join passes p on p.id = r.pass_id where r.track=? and r.addr=? "
                "order by r.pass_id", (track, best)).fetchall()
        reads = [{"pass": pid, "kind": k, "direction": d, "offset": off, "ok": bool(ok),
                  "bad": len(json.loads(bad)), "source": srcr, "quality": q, "missing": mp}
                 for pid, k, d, off, ok, bad, srcr, q, mp in rows]
        region = next((r.id for r in self.regions if r.track == track and best in r.addrs), None)
        return {"track": track, "addr": best, "range": [a0, a1], "range_counts": counts, "state": state,
                "src": src, "missing": missing, "total": self.cart.block_bytes if self.cart else 512,
                "verify": (self.blocks.get((track, best)) or {}).get("verify"),
                "reads": reads, "region": region}

    # ------------------------------------------------------------------ manual recovery
    def _manual_region(self, region_id):
        self._need_cart()
        self._check_slip_lock()
        self._check_condition()
        r = self._region_by_id(int(region_id))
        if r is None:
            raise Interlock(f"region {region_id} no longer exists - the map was rebuilt; select it again")
        return r

    def _align_key(self, r):
        return f"{r.track}:{round(r.start)}"

    def _align_window(self, r, toward):
        """Good tape next to a region for an alignment sweep, on the side the head approaches from when
        travelling `toward`:  [far] run-up | sample | run-up [near] margin | region.  The passes go far->near
        and back, so they never reach the region and never turn around inside an end zone."""
        cpb, ru, mg = self.cart.counts_per_block, self.s.runup_counts, self.s.margin_counts
        span = self.s.align_blocks * cpb
        L, ez = self.cart.track_length, self.s.end_zone_counts
        for d in (toward, REVERSE if toward == FORWARD else FORWARD):
            if d == FORWARD:
                near = r.start - mg
                far = near - 2 * ru - span
                ok = far >= ez
                sample = (far + ru, near - ru)
            else:
                near = r.end + mg
                far = near + 2 * ru + span
                ok = far <= L - ez
                sample = (near + ru, far - ru)
            if ok:
                # blocks of other damaged regions inside the window are left out of the measurement
                skip = [(o.start, o.end) for o in self.regions
                        if o is not r and o.track == r.track and o.end >= min(far, near) and o.start <= max(far, near)]
                return {"toward": d, "far": far, "near": near, "sample": sample, "skip": skip}
        raise Interlock(f"no room for an alignment sweep next to region {r.id}: it is too close to the ends of "
                        "the tape")

    def offsets_available(self):
        return offset_choices(self.b.capabilities())

    def measure_alignment(self, region: int, offsets: Optional[List[int]] = None):
        """Score the timing quality of good tape just before a damaged region at each head offset, and pick
        the best. Each offset gets one pass towards the region (stopping short of it) and one back, and
        both are measured. The region itself is never read."""
        r = self._manual_region(region)
        avail = self.offsets_available()
        if len(avail) < 2:
            raise Interlock("this drive cannot offset the head yet, so there is nothing to sweep")
        offs = [o for o in (offsets or avail) if o in avail]
        order = sorted(offs, key=lambda o: (abs(o), -o))           # 0, +1, -1, +2, -2
        win = self._align_window(r, self.cart.direction(r.track))
        back = REVERSE if win["toward"] == FORWARD else FORWARD
        self.stop_flag.clear()
        self.pause_flag.clear()
        results = {}
        try:
            here = self.b.position()
            if abs(here - win["far"]) > 4 * self.cart.counts_per_block:
                self.ctx = {"kind": "position", "region": r}
                self._activity("position", f"Alignment for region {r.id}: moving into position",
                               "Winding to the run-up point on good tape before the damage")
                self._pass("position", r.track, FORWARD if win["far"] > here else REVERSE, None, win["far"],
                           reason=f"alignment start for region {r.id}")
            for i, o in enumerate(order):
                self._check_stop()
                self._check_pause()
                qs = {"toward": [], "back": []}
                for leg, d, target in (("toward", win["toward"], win["near"]), ("back", back, win["far"])):
                    self.ctx = {"kind": "align", "region": r, "offset": o, "sample": win["sample"]}
                    self._activity("align", f"Measuring head alignment for region {r.id}",
                                   f"Head offset {o:+d} ({i + 1} of {len(order)}), {leg} pass over "
                                   f"{self.s.align_blocks} good blocks; the damage itself is not read",
                                   done=i, total=len(order))
                    self._pass("align", r.track, d, None, target, reason=f"alignment {o:+d} for region {r.id}",
                               offset=o)
                    lo, hi = win["sample"]
                    qs[leg] = []
                    for rd in self.last_readings:
                        p = self.cart.block_position(rd.track, rd.addr)
                        if lo <= p <= hi and not any(a - 3 <= p <= b + 3 for a, b in win["skip"]):
                            qs[leg].append(rd)
                results[o] = self._align_point(qs["toward"], qs["back"])
                self.emit({"event": "alignment_point", "region": r.id, "offset": o, **results[o]})
                v = results[o]
                self.log(f"alignment region {r.id}, offset {o:+d}: median quality "
                         + (f"{v['median']:.1f}, p10 {v['p10']:.1f}" if v["median"] is not None else "n/a")
                         + f" over {v['n']} good blocks, {v['bad']} failed, {v['missing']} with missing pulses")
        except Paused:
            self._pause_note("Alignment sweep paused; measured offsets are kept.")
        except Stopped:
            self._activity("stopped", "Stopped", "Tape stopped; measured offsets are kept.")
        except Interlock as e:
            self._interlocked(None, e)
        best, plateau, edges = self._best_offset(results)
        res = {"region": r.id, "track": r.track, "toward": win["toward"],
               "offsets": {str(k): v for k, v in sorted(results.items())}, "best": best,
               "plateau": plateau, "edges": edges,
               "complete": len(results) == len(order), "time": time.time()}
        self.alignment[self._align_key(r)] = res
        self._save()
        if best is not None and res["complete"]:
            meds = ", ".join(f"{o:+d}: {v['median']:.0f}/{v['bad']}" if o else f"0: {v['median']:.0f}/{v['bad']}"
                             for o, v in sorted(results.items()) if v["median"] is not None)
            note = ""
            if plateau and not (edges["low"] and edges["high"]):
                side = "either side" if not (edges["low"] or edges["high"]) else \
                    ("the - side" if not edges["low"] else "the + side")
                note = (f" No fall-off found on {side} within the offsets this drive allows, so the best offset is "
                        "the middle of what could be tried, not a measured centre.")
            self._activity("done", f"Alignment measured: best head offset {best:+d}" if best else
                           "Alignment measured: best on the track centre",
                           f"Median quality / failed blocks by offset: {meds}.{note}")
        self.emit({"event": "alignment", **res})
        return res

    @staticmethod
    def _align_point(toward, back):
        """Summarise the readings of good tape at one offset. Measured on the real drive (2026-12-14, docs/
        READ_STRATEGY.md): the median timing quality stays flat across the whole usable window and only
        drops at its edges, so the edges are what is measured - failed blocks, missing pulses and the
        10th-percentile quality - not the highest median."""
        def med(v):
            v = sorted(v)
            return v[len(v) // 2] if v else None
        rds = toward + back
        good = sorted(r.quality for r in rds if r.ok and r.quality >= 0)
        return {"median": med(good), "p10": (good[len(good) // 10] if good else None), "n": len(good),
                "bad": sum(1 for r in rds if not r.ok), "missing": sum(1 for r in rds if r.missing_pulses > 0),
                "toward": med([r.quality for r in toward if r.ok and r.quality >= 0]),
                "back": med([r.quality for r in back if r.ok and r.quality >= 0])}

    def _best_offset(self, results):
        """Floppy-style alignment: find the offsets that read as well as the cleanest one (the plateau), and
        take the middle of the plateau - the centre between the fall-offs. Returns (best, plateau, edges);
        edges says whether a fall-off was actually seen below and above the plateau."""
        pts = {o: v for o, v in results.items() if v.get("median") is not None and v["n"] >= 5}
        if not pts:
            return None, [], {"low": False, "high": False}
        frac = {o: v["bad"] / (v["n"] + v["bad"]) for o, v in pts.items()}
        p10 = {o: (v["p10"] if v.get("p10") is not None else v["median"]) for o, v in pts.items()}
        cleanest, top = min(frac.values()), max(p10.values())
        ok = {o for o in pts if frac[o] <= cleanest + self.s.align_bad_margin and p10[o] >= top - self.s.align_plateau}
        order = sorted(results)
        anchor = max(ok, key=lambda o: (p10[o] - 50 * frac[o], -abs(o)))
        i = j = order.index(anchor)            # the contiguous run of plateau offsets around the anchor
        while i > 0 and order[i - 1] in ok:
            i -= 1
        while j < len(order) - 1 and order[j + 1] in ok:
            j += 1
        plateau = order[i:j + 1]
        mid = (plateau[0] + plateau[-1]) / 2
        best = min(plateau, key=lambda o: (abs(o - mid), abs(o)))
        return best, plateau, {"low": i > 0, "high": j < len(order) - 1}

    def manual_reread(self, region: int, direction: str = "auto", offset: int = 0, passes: int = 1,
                      alternate: bool = False, confirm_over_budget: bool = False):
        """Re-read one region with chosen settings. Same gentle motion as the plan: run-up, one smooth
        pass through, carry on past, rests in between."""
        r = self._manual_region(region)
        offset = int(offset)
        if offset not in self.offsets_available():
            raise Interlock(f"head offset {offset:+d} is not available on this drive")
        passes = max(1, min(10, int(passes)))
        if r.passes + passes > r.budget and not confirm_over_budget:
            raise Interlock(f"region {r.id} has used {r.passes} of its {r.budget} re-read attempts; "
                            f"{passes} more would go over budget (confirm to continue)")
        d0 = self.cart.direction(r.track) if direction not in (FORWARD, REVERSE) else direction
        first, last, track = min(r.addrs), max(r.addrs), r.track
        start_bad = self._unrecovered(r)
        self.stop_flag.clear()
        self.pause_flag.clear()
        done = 0
        try:
            for k in range(passes):
                self._check_stop()
                self._check_pause()
                d = d0 if not alternate or k % 2 == 0 else (REVERSE if d0 == FORWARD else FORWARD)
                self._activity("reread", f"Manual re-read: region {r.id}, attempt {r.passes + 1}",
                               f"Blocks {first:,}-{last:,}, {self._unrecovered(r)} still bad. Reading {d}, head "
                               + (f"offset {offset:+d}" if offset else "on track centre")
                               + (" (over budget, confirmed)" if r.passes + 1 > r.budget else ""),
                               done=k + 1, total=passes)
                self._reread(r, d, attempt=r.passes + 1, offset=offset)
                done += 1
                if self._unrecovered(r) == 0:
                    break
        except Paused:
            self._pause_note("Manual re-read paused between passes.")
        except Stopped:
            self._activity("stopped", "Stopped", "Tape stopped.")
        except Interlock as e:
            self._interlocked(None, e)
        snap = self._snapshot()
        still = sum(1 for a in range(first, last + 1) if snap.get((track, a)) == BAD)
        self.build_map()
        if done:
            self._activity("done", f"Manual re-read finished: {start_bad - still} of {start_bad} recovered",
                           f"Region blocks {first:,}-{last:,}: {still} still bad after {done} pass"
                           f"{'es' if done != 1 else ''}")
        return {"passes": done, "recovered": start_bad - still, "still_bad": still,
                "quality": self.last_quality, "summary": self.summary()}

    def manual_track(self, track: int, passes: int = 1, offset: int = 0, confirm_over_budget: bool = False):
        """Re-read one whole track by hand: from its start to its end in the track's own direction, as in the
        survey. Counts as one attempt for every damaged region on it."""
        self._need_cart()
        self._check_slip_lock()
        self._check_condition()
        t = int(track)
        if not 0 <= t < self.cart.tracks or t in self.track_blank:
            raise Interlock(f"track {t} has no data")
        regs = [r for r in self.regions if r.track == t and self._unrecovered(r) > 0]
        if not regs:
            raise Interlock(f"track {t} has no damaged blocks left")
        offset = int(offset)
        if offset not in self.offsets_available():
            raise Interlock(f"head offset {offset:+d} is not available on this drive")
        passes = max(1, min(5, int(passes)))
        over = [r for r in regs if r.passes + passes > r.budget]
        if over and not confirm_over_budget:
            raise Interlock(f"{len(over)} of the {len(regs)} damaged regions on track {t} would go over their wear "
                            "budget (confirm to continue)")
        d = self.cart.direction(t)
        start_bad = sum(self._unrecovered(r) for r in regs)
        self.stop_flag.clear()
        self.pause_flag.clear()
        done = 0
        try:
            for k in range(passes):
                self._check_stop()
                self._check_pause()
                live = [r for r in regs if self._unrecovered(r) > 0]
                if not live:
                    break
                self._set_state("rereading", f"manual: whole track {t}")
                self._activity("reread", f"Manual re-read: whole track {t}",
                               f"{sum(self._unrecovered(r) for r in live):,} bad blocks in {len(live)} regions, one "
                               f"continuous pass {d}, head " + (f"offset {offset:+d}" if offset else "on track centre"),
                               done=k + 1, total=passes)
                self._reread_track(t, live, d, offset=offset)
                done += 1
                self._save()
        except Paused:
            self._pause_note("Manual re-read paused between passes.")
        except Stopped:
            self._activity("stopped", "Stopped", "Tape stopped.")
        except Interlock as e:
            self._interlocked(None, e)
        still = sum(self._unrecovered(r) for r in regs)
        self.build_map()
        if done:
            self._activity("done", f"Track {t} re-read: {start_bad - still:,} of {start_bad:,} recovered",
                           f"{still:,} still bad after {done} whole-track pass{'es' if done != 1 else ''}")
        self._set_state("ready")
        return {"passes": done, "recovered": start_bad - still, "still_bad": still,
                "quality": self.last_quality, "summary": self.summary()}

    def _span(self, region_ids):
        """Regions picked together (manual mode): all on one track. Returns (track, lo, hi, regions), where the
        regions are every damaged region inside lo..hi - the pass reads them all anyway."""
        rs = [self._region_by_id(int(i)) for i in region_ids]
        if not rs or any(r is None for r in rs):
            raise Interlock("a region picked no longer exists - the map was rebuilt; pick them again")
        if len({r.track for r in rs}) != 1:
            raise Interlock("regions read together must be on the same track")
        t, lo, hi = rs[0].track, min(r.start for r in rs), max(r.end for r in rs)
        inside = [r for r in self.regions if r.track == t and r.start >= lo and r.end <= hi and
                  self._unrecovered(r) > 0]
        return t, lo, hi, inside

    def _read_span(self, t, live, d, offset=0):
        """One pass over several damaged regions of track t: from a run-up before the first to past the last,
        in direction d. Counts as one attempt for each of them."""
        L = self.cart.track_length
        lo, hi = min(r.start for r in live), max(r.end for r in live)
        a0 = max(self.s.end_zone_counts, lo - self.s.reread_runup_counts)
        a1 = min(L - self.s.end_zone_counts, hi + self.s.reread_runup_counts)
        stage, finish = ((a0, a1 + self.s.reread_margin_counts) if d == FORWARD
                         else (a1, a0 - self.s.reread_margin_counts))
        span = Region(id=min(r.id for r in live), track=t, start=lo, end=hi,
                      unrecovered=sum(self._unrecovered(r) for r in live),
                      addrs=sorted({a for r in live for a in r.addrs}))
        here = self.b.position()
        if abs(here - stage) > self.cart.counts_per_block * 4 and not self._on_the_way(here, stage, d):
            self.ctx = {"kind": "position", "region": span, "strip": [stage, finish]}
            self._pass("position", t, FORWARD if stage > here else REVERSE, None, stage,
                       reason=f"approach {len(live)} regions on track {t}")
        before = self._snapshot()
        self.ctx = {"kind": "reread", "region": span, "strip": [stage, finish]}
        self._pass("reread", t, d, None, finish, reason=f"re-read {len(live)} regions together", offset=offset)
        items = []
        for r in live:
            r.passes += 1
            items += self._block_results(r, before, r.passes, d, offset, emit=False)
        self._emit_results(items)

    def manual_span(self, regions, passes: int = 1, offset: int = 0, confirm_over_budget: bool = False):
        """Re-read several damaged regions of one track in one pass (manual mode): from a run-up before the
        first to past the last, in the track's own direction. Counts as one attempt for every damaged region
        in between."""
        self._need_cart()
        self._check_slip_lock()
        self._check_condition()
        t, lo, hi, regs = self._span(regions)
        if not regs:
            raise Interlock("no damaged blocks left in those regions")
        offset = int(offset)
        if offset not in self.offsets_available():
            raise Interlock(f"head offset {offset:+d} is not available on this drive")
        passes = max(1, min(5, int(passes)))
        over = [r for r in regs if r.passes + passes > r.budget]
        if over and not confirm_over_budget:
            raise Interlock(f"{len(over)} of the {len(regs)} regions would go over their wear budget (confirm to "
                            "continue)")
        d = self.cart.direction(t)
        start_bad = sum(self._unrecovered(r) for r in regs)
        self.stop_flag.clear()
        self.pause_flag.clear()
        done = 0
        try:
            for k in range(passes):
                self._check_stop()
                self._check_pause()
                live = [r for r in regs if self._unrecovered(r) > 0]
                if not live:
                    break
                self._set_state("rereading", f"manual: {len(live)} regions on track {t}")
                self._activity("reread", f"Manual re-read: {len(live)} regions on track {t} together",
                               f"{sum(self._unrecovered(r) for r in live):,} bad blocks, one pass {d}, head " +
                               (f"offset {offset:+d}" if offset else "on track centre"), done=k + 1, total=passes)
                self._read_span(t, live, d, offset)
                done += 1
                self._save()
        except Paused:
            self._pause_note("Manual re-read paused between passes.")
        except Stopped:
            self._activity("stopped", "Stopped", "Tape stopped.")
        except Interlock as e:
            self._interlocked(None, e)
        still = sum(self._unrecovered(r) for r in regs)
        self.build_map()
        if done:
            self._activity("done", f"{len(regs)} regions re-read: {start_bad - still:,} of {start_bad:,} recovered",
                           f"{still:,} still bad after {done} pass{'es' if done != 1 else ''}")
        self._set_state("ready")
        return {"passes": done, "recovered": start_bad - still, "still_bad": still,
                "quality": self.last_quality, "summary": self.summary()}

    def estimate_read(self, region: Optional[int] = None, track: Optional[int] = None, passes: int = 1,
                      regions: Optional[list] = None):
        """What a manual read would cost the tape: travel (approach included), motor starts, time with rests.
        Uses the last known head position; the drive is not asked."""
        if not self.cart:
            return None
        passes = max(1, min(10, int(passes)))
        L, cpb = self.cart.track_length, self.cart.counts_per_block
        here = self.last_pos if self.last_pos is not None else -120.0
        motions = []
        if regions:
            try:
                t, s0, s1, _ = self._span(regions)
            except Interlock:
                return None
            region, r = True, Region(id=-1, track=t, start=s0, end=s1, addrs=[], unrecovered=0)
        elif region is not None:
            r = self._region_by_id(int(region))
        if region is not None:
            if r is None:
                return None
            d = self.cart.direction(r.track)
            lo = max(self.s.end_zone_counts, r.start - self.s.reread_runup_counts)
            hi = min(L - self.s.end_zone_counts, r.end + self.s.reread_runup_counts)
            stage, finish = ((lo, hi + self.s.reread_margin_counts) if d == FORWARD
                             else (hi, lo - self.s.reread_margin_counts))
            near = cpb * 4
        else:
            d = self.cart.direction(int(track))
            stage, finish = (-120.0, float(L)) if d == FORWARD else (float(L - 100), -120.0)
            near = 2 * self.s.end_zone_counts
        for _ in range(passes):
            if abs(here - stage) > near and not (region is not None and self._on_the_way(here, stage, d)):
                motions.append((here, stage))
                here = stage
            motions.append((here, finish))
            here = finish
        travel = sum(abs(b - a) for a, b in motions)
        secs, last = travel / COUNTS_PER_S, self.last_direction
        for a, b in motions:
            dr = FORWARD if b > a else REVERSE
            secs += self.s.reverse_rest_s if last and dr != last else self.s.min_rest_s
            last = dr
        return {"travel_counts": round(travel), "feet": round(travel * INCH_PER_COUNT / 12),
                "starts": len(motions), "seconds": round(secs)}

    def first_look(self):
        """A short read of the start of track 0 before the survey: is the tape fit for a full pass? Reads
        Settings.first_look_frac of the track from BOT, stops, and reports what it saw; the operator then looks
        at the brake band and the head before committing the tape to a survey."""
        self._need_cart()
        self._check_slip_lock()
        self._check_condition()
        self.stop_flag.clear()
        self.pause_flag.clear()
        t, d = 0, self.cart.direction(0)
        n_blocks = max(200, int(self.cart.blocks_per_track * self.s.first_look_frac))
        end = self.cart.lead_in + n_blocks * self.cart.counts_per_block
        try:
            if self.b.position() > self.s.end_zone_counts:
                self.ctx = {"kind": "position"}
                self._pass("position", t, REVERSE, None, None, reason="wind to BOT for the first look")
            self._set_state("first-look", "track 0")
            self._activity("survey", "First look - start of track 0",
                           f"About {n_blocks:,} blocks from BOT, one smooth pass, then the tape stops")
            self.ctx = {"kind": "first_look"}
            self._pass("first_look", t, d, None, end, reason="first look at the start of track 0")
        except Stopped:
            self._activity("stopped", "Stopped", "Tape stopped.")
            return {"stopped": True, "summary": self.summary()}
        except Interlock as e:
            self._interlocked(None, e)
            return {"error": str(e), "summary": self.summary()}
        rds = self.last_readings
        good = [r for r in rds if r.ok]
        qs = [r.quality for r in good if r.quality >= 0]
        res = {"read": len(rds), "good": len(good), "bad": len(rds) - len(good),
               "quality": round(cond.median(qs), 1) if qs else None,
               "missing_per_block": round(sum(r.missing_pulses for r in rds) / len(rds), 2) if rds else None,
               "feet": round(abs(end + 120) * INCH_PER_COUNT / 12)}
        self.first_look_result = res
        self._save()
        self.build_map() if self.regions else None
        q = f", timing quality {res['quality']:.0f}" if res["quality"] is not None else ""
        self.log(f"first look: {res['read']:,} blocks read, {res['bad']} bad{q}")
        self._set_state("ready")
        self._activity("done", f"First look: {res['read']:,} blocks, {res['bad']} bad" + q,
                       "The tape is stopped near the start of track 0. Look at the brake band for oxide (it shows "
                       "there first) and, if you want to, wipe the head and look at the swab. If you take the "
                       "cartridge out, run Setup again after putting it back: the drive rewinds it when it goes "
                       "in.")
        return {**res, "summary": self.summary()}

    # ------------------------------------------------------------------ condition monitor
    def _limits(self):
        return cond.Limits(drop_points=self.s.condition_drop_points, drop_frac=self.s.condition_drop_frac)

    def _watch_quality(self, kind, track, offset, rds, pid):
        """After each pass: compare the timing quality of blocks read cleanly before with this read of them,
        keep the history up to date, and pause the work if the tape or head is getting worse."""
        self.last_quality = None
        if offset:                       # off the track centre a block scores lower anyway: not comparable
            return
        lim = self._limits()
        good = [r for r in rds if r.ok and r.quality >= 0 and r.track == track]
        with self.blocks_lock:
            hist = {r.addr: self.qhist.get((track, r.addr)) for r in good}
        prev = [(r.position, r.addr, hist[r.addr][1], r.quality) for r in good if hist[r.addr]]
        c, since = None, ""
        if prev:
            c = cond.compare(prev, lim)
            since = "the previous read of the same blocks"
            if c:
                self.last_quality = {"n": c["n"], "before": c["before"], "now": c["now"]}
                self.log(f"pass {pid}: timing quality {c['now']:.0f} on {c['n']:,} blocks read cleanly before "
                         f"(previous read {c['before']:.0f})")
                if not c["warn"]:
                    c2 = cond.compare([(p, a, hist[a][0], q) for p, a, _, q in prev], lim)
                    if c2 and c2["warn"]:
                        c, since = c2, "the first read of the same blocks"
        elif kind == "survey" and len(good) >= lim.min_blocks:
            qm = cond.median([r.quality for r in good])
            d = self.cart.direction(track)
            ref = [(t, q) for t, q in self.survey_q.items() if t != track and self.cart.direction(t) == d][:2]
            self.survey_q.setdefault(track, qm)
            c = cond.compare_tracks(qm, [q for _, q in ref], lim)
            since = "track" + ("s " if len(ref) > 1 else " ") + " and ".join(str(t) for t, _ in ref) + \
                " (the first surveyed in this direction)"
            if c:
                self.last_quality = {"n": len(good), "before": c["before"], "now": c["now"]}
        with self.blocks_lock:
            for r in good:
                h = self.qhist.get((track, r.addr))
                if h is None:
                    self.qhist[(track, r.addr)] = [r.quality, r.quality]
                else:
                    h[1] = r.quality
        if c and c["warn"] and self.s.condition_monitor:
            text = cond.advice(c, track, since)
            self.condition = {**c, "track": track, "pass": pid, "since": since, "text": text, "acked": False}
            self.log("condition monitor: " + text, "warn")
            self.emit({"event": "condition", **self.condition})
            self.pause_flag.set()        # the work stops after this pass (the survey: before the next track)

    def _check_condition(self):
        c = self.condition
        if c and not c.get("acked"):
            raise Interlock(f"the condition monitor saw timing quality fall on track {c['track']} (pass {c['pass']}):"
                            " check the head and the tape, then confirm to continue")

    def ack_condition(self):
        if self.condition and not self.condition.get("acked"):
            self.condition["acked"] = True
            self.log("condition warning acknowledged: head and tape checked by the operator")
            self._save()
        return self.summary()

    def _pause_note(self, text):
        c = self.condition
        if c and not c.get("acked"):
            where = (f"around blocks {c['blocks'][0]:,}-{c['blocks'][1]:,}" if c.get("blocks")
                     else "all along the pass")
            self._activity("condition", "Paused: check the head and the tape",
                           f"Timing quality on track {c['track']} fell from {c['before']:.0f} to {c['now']:.0f}, "
                           f"{where}. See the warning above the map.")
        else:
            self._activity("paused", "Paused", text)

    def _quality_layer(self, bins=600):
        """Median timing quality of the latest clean read, in equal stretches of block numbers per track; 'ref' is
        the tape's typical quality (median of every block's latest clean read), which the map colours against."""
        key = (self.pass_count, bins, self.cart.blocks_per_track)
        if self._qmap and self._qmap[0] == key:
            return self._qmap[1]
        bpt = self.cart.blocks_per_track
        size = max(1, math.ceil(bpt / bins))
        n = math.ceil(bpt / size)
        with self.blocks_lock:
            items = list(self.qhist.items())
        acc = {}
        for (t, a), (_, last) in items:
            acc.setdefault((t, a // size), []).append(last)
        allq = sorted(last for _, (_, last) in items)
        tracks = [[-1.0] * n for _ in range(self.cart.tracks)]
        for (t, k), v in acc.items():
            if 0 <= t < self.cart.tracks and 0 <= k < n:
                tracks[t][k] = round(cond.median(v), 1)
        data = {"bin": size, "ref": allq[len(allq) // 2] if allq else None, "tracks": tracks}
        self._qmap = (key, data)
        return data

    def _on_the_way(self, here, stage, direction):
        """The head is before the run-up point in the direction of the read: no separate approach (stop, rest,
        start again) is needed - the read just starts here and carries on through the region (2026-12-31)."""
        return (direction == FORWARD and here < stage) or (direction == REVERSE and here > stage)

    def _reread(self, r: Region, direction, attempt=1, offset=0):
        """Approach from a run-up outside the region, pass through, carry on past it."""
        L = self.cart.track_length
        lo = max(self.s.end_zone_counts, r.start - self.s.reread_runup_counts)
        hi = min(L - self.s.end_zone_counts, r.end + self.s.reread_runup_counts)
        stage, finish = ((lo, hi + self.s.reread_margin_counts) if direction == FORWARD
                         else (hi, lo - self.s.reread_margin_counts))
        here = self.b.position()
        if abs(here - stage) > self.cart.counts_per_block * 4 and not self._on_the_way(here, stage, direction):
            to_dir = FORWARD if stage > here else REVERSE
            self.ctx = {"kind": "position", "region": r, "strip": [stage, finish]}
            self._pass("position", r.track, to_dir, None, stage, reason=f"approach region {r.id}")
        before = self._snapshot()
        self.ctx = {"kind": "reread", "region": r, "strip": [stage, finish]}
        self._pass("reread", r.track, direction, None, finish, reason=f"re-read region {r.id}", region=r,
                   offset=offset)
        self._block_results(r, before, attempt, direction, offset)

    def _reread_track(self, t, regs, direction, offset=0):
        """Whole-track re-read: from the track's start to its end in one pass, as in the survey. Counts as one
        attempt for every region on the track."""
        start_end = -120.0 if direction == FORWARD else float(self.cart.track_length - 100)
        if abs(self.b.position() - start_end) > 2 * self.s.end_zone_counts:
            back = REVERSE if direction == FORWARD else FORWARD
            self.ctx = {"kind": "position"}
            self._pass("position", t, back, None, None, reason=f"wind to the start of track {t}")
        before = self._snapshot()
        self.ctx = {"kind": "reread"}
        self._pass("reread", t, direction, None, None, reason=f"whole-track re-read of track {t}", offset=offset)
        items = []
        for r in regs:
            r.passes += 1
            items += self._block_results(r, before, r.passes, direction, emit=False)
        ok = sum(1 for i in items if i["ok"])
        self.log(f"track {t}: whole-track re-read recovered {ok:,} of {len(items):,} damaged blocks")
        self._emit_results(items)

    RESULTS_MAX = 400      # per results event: every recovered block, failing ones up to this many

    def _block_results(self, r: Region, before, attempt, direction, offset=0, emit=True):
        """Per-block outcome of one re-read attempt, in the order the head met them. emit=False: return the
        items instead (a whole-track re-read sends one event for all its regions)."""
        rising = direction == self.cart.direction(r.track)
        items = []
        with self.blocks_lock:
            for a in sorted(r.addrs, reverse=not rising):
                was = before.get((r.track, a))
                if was in (GOOD, RECOVERED):
                    continue
                b = self.blocks.get((r.track, a), {})
                st = b.get("state")
                if st in (GOOD, RECOVERED):
                    how = {"multipass": f"combined {len(b['fails'])} damaged reads" +
                                        (", CRC checked" if b.get("verify") else ""),
                           "dpll-retry": "tracking-PLL retry", "flux": "clean read"}.get(b.get("src"), b.get("src"))
                    if offset:
                        how = f"head offset {offset:+d}, {how}"
                    short = {"multipass": f"{len(b['fails'])} reads combined" +
                                          (", CRC checked" if b.get("verify") else ""), "dpll-retry": "PLL retry",
                             "flux": "clean read"}.get(b.get("src"), b.get("src"))
                    items.append({"kind": "block", "track": r.track, "addr": a, "attempt": attempt,
                                  "ok": True, "how": short, "offset": offset,
                                  "text": f"Block {a:,}: recovered on attempt {attempt} ({how})"})
                else:
                    fails = b.get("fails") or [set()]
                    missing = len(set.intersection(*fails))
                    uv = b.get("src") == "unverified"
                    items.append({"kind": "block", "track": r.track, "addr": a, "attempt": attempt, "ok": False,
                                  "missing": missing, "total": self.cart.block_bytes, "offset": offset,
                                  "note": "reads combined, but not CRC-consistent yet" if uv else "",
                                  "text": f"Block {a:,}: {missing} of {self.cart.block_bytes} bytes still "
                                          f"failing after attempt {attempt}" +
                                          (f" (head offset {offset:+d})" if offset else "")})
        if not emit:
            return items
        self._emit_results(items)

    def _emit_results(self, items):
        counts = [sum(1 for i in items if i["ok"]), sum(1 for i in items if not i["ok"])]
        if len(items) > self.RESULTS_MAX:
            ok = [i for i in items if i["ok"]]
            fail = [i for i in items if not i["ok"]]
            keep = set(map(id, ok + fail[:max(0, self.RESULTS_MAX - len(ok))]))
            items = [i for i in items if id(i) in keep]
        if items:
            self.emit({"event": "results", "items": items, "counts": counts})

    def export(self):
        rep = os.path.join(self.dir, "report.txt")
        s = self.summary()
        with open(rep, "w") as f:
            f.write(json.dumps(s, indent=1))
        self.log(f"report written: {rep}")
        out = {"report": rep, "summary": s}
        if getattr(self.b, "track_base", None) is not None:      # real drive: build the tape image too
            from .export import export_project
            self._activity("export", "Writing the tape image", "Decoding the stored captures - the tape does not "
                           "move. Passes decoded before are reused, and other projects of this same cartridge "
                           "are found and their reads pooled with this one's.")
            last = {}

            def progress(pid, f):
                pct = int(f * 100)
                if last.get(pid) != pct:
                    last[pid] = pct
                    self.emit({"event": "detail", "text": f"decoding pass {pid}: {pct} %"})
            res = export_project(self.dir, log_fn=lambda m: (self.log(m),
                                                             self.emit({"event": "detail", "text": m})),
                                 progress=progress)
            out.update(res)
            if res.get("fingerprint"):
                self.fingerprint = res["fingerprint"]
                self._save()
            self._activity("done", "Tape image written",
                           f"{res['blocks']:,} blocks, {res['bad']} bad - {res['tap']}" +
                           (f"; combined with {len(res['combined'])} other read(s) of this cartridge"
                            if res.get("combined") else ""))
        return out

    # ------------------------------------------------------------------ the one place the tape moves
    def _pass(self, kind, track, direction, start, end, reason, region: Optional[Region] = None, offset=0):
        """One pass, from wherever the tape is, in `direction`, to `end` (None = the end of the tape).
        If the capture drops out on the way, what was read is kept, the tape is stopped, and after the usual
        rest the pass carries on from where the tape stopped, in the same direction, with a new capture - up
        to Settings.capture_resumes times. (2026-12-14: the analyzer dropped out in ~3 of 15 long passes,
        only ever while the tape moved.) Blocks that passed the head while nothing recorded are found by
        _mark_missing after a survey and re-read like any damaged stretch."""
        total, rds_all = 0, []
        for seg in range(self.s.capture_resumes + 1):
            n, died = self._pass_once(kind, track, direction, start, end,
                                      reason if seg == 0 else f"{reason} - resumed after capture dropout {seg}",
                                      region if seg == 0 else None, offset)
            total += n
            rds_all += self.last_readings
            if not died:
                break
            if seg == self.s.capture_resumes:
                self.last_readings = rds_all
                raise Interlock(f"capture stopped while the tape was moving ({died}); {seg} automatic "
                                "resume(s) used up - what was read is kept")
            self.log(f"capture dropped out on track {track} ({died}); kept {n} blocks, resuming {direction} "
                     "from here after the rest", "warn")
            self.emit({"event": "detail", "text": "Capture dropped out - kept what was read; resuming from here "
                                                  "after the rest"})
        self.last_readings = rds_all
        return total

    def _pass_once(self, kind, track, direction, start, end, reason, region: Optional[Region] = None, offset=0):
        """Returns (blocks read, None) or, when the capture died while moving, (blocks read, why)."""
        with self.lock:
            self._rest_if_needed(direction)
            self.b.seek_track(track, offset) if offset else self.b.seek_track(track)
            self.pass_count += 1
            pid = self.pass_count
            pdir = os.path.join(self.dir, "passes")
            used = {n[4:8] for n in os.listdir(pdir) if n.startswith("pass")} if os.path.isdir(pdir) else set()
            while self.db.execute("select 1 from passes where id = ?", (pid,)).fetchone() or f"{pid:04d}" in used:
                pid += 1                       # never reuse a pass number, never overwrite a capture
            self.pass_count = pid
            cap = os.path.join(pdir, f"pass{pid:04d}_{kind}_t{track}_{direction}.cap")
            self.b.start_capture(cap)
            if not self.b.capture_alive():
                raise Interlock("capture is not running - tape not moved")
            p0, t0 = self.b.position(), self.b.now()
            self._motion("start", pass_id=pid, kind=kind, track=track, direction=direction, pos=p0, reason=reason,
                         head_offset=offset)
            ended = "end of tape"
            died = None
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
                        died = getattr(self.b, "capture_problem", lambda: "")() or "capture ended"
                        break
                    lead = self.coast.get(direction, 0.0)     # stop this much early: the tape coasts on
                    if end is not None and ((direction == FORWARD and pos >= end - lead) or
                                            (direction == REVERSE and pos <= end + lead)):
                        ended = "target reached"
                        break
                    self.last_pos = pos
                    if time.time() - last_emit > 0.1:
                        addr = self._addr_at(track, pos)
                        ev = {"event": "head", "track": track, "pos": pos, "direction": direction, "pass": pid,
                              "addr": self._seen_addr(track, pos), "detail": self._head_detail(track, direction, addr)}
                        ctx = self.ctx or {}
                        if ctx.get("strip"):
                            r = ctx["region"]
                            ev.update(strip=ctx["strip"], region_pos=[r.start, r.end],
                                      region_addrs=[min(r.addrs), max(r.addrs)], phase=ctx["kind"])
                        self.emit(ev)
                        last_emit = time.time()
                if getattr(self.b, "ended", None):
                    ended = self.b.ended
            finally:
                self.b.stop()
                p1 = self.b.position()
                self.last_pos = p1
                if ended == "target reached" and end is not None and \
                        abs(end - p0) > 3 * max(150.0, self.coast.get(direction, 0.0)):
                    # only from moves long enough to reach full speed: a short move runs its minimum distance
                    # whatever the target (2027-01-01, SLR5: a 119-count move ran 594 counts)
                    # how far the tape ran past the target with the lead in use: learn the coast (2026-12-31,
                    # SLR5: 247 counts = 38 in past a "move tape here" target)
                    past = (p1 - end) if direction == FORWARD else (end - p1)
                    new = max(0.0, min(1500.0, self.coast.get(direction, 0.0) + past))
                    self.coast[direction] = round(0.5 * self.coast.get(direction, 0.0) + 0.5 * new
                                                  if direction in self.coast else new, 1)
                cap = self.b.stop_capture()
                self.last_motion_end = self.b.now()
                self.last_direction = direction
                self._motion("stop", pass_id=pid, pos=p1, why=ended)
                self.emit({"event": "head", "track": track, "pos": p1, "direction": None, "pass": pid,
                           "addr": self._seen_addr(track, p1)})
            against = direction != self.cart.direction(track) and \
                not self.b.capabilities().get("read_against_direction", True)
            if against:
                # the drive cannot read a track against the direction it was written in (0 blocks in every test):
                # the capture is kept - the tape never moves without one - but decoding it would only take time
                rds = []
                self.emit({"event": "detail", "text": "Tape stopped - against the recording direction, capture kept "
                                                      "but not decoded"})
            else:
                self.emit({"event": "detail", "text": "Tape stopped - decoding the capture..."})
                rds = self._decode(cap)
            cprows = []
            for rd in rds:
                cp = getattr(rd, "copy", None)
                if cp and not rd.ok:
                    self.copies.setdefault((rd.track, rd.addr), []).append(dict(cp, **{"pass": pid}))
                    cprows.append((pid, rd.track, rd.addr, cp["tape_addr"], cp["payload"], cp["mask"],
                                   json.dumps([(p.hex(), m.hex()) for p, m in cp["alt"]]), int(cp["crc_kx"][0]),
                                   int(cp["crc_kx"][1]), rd.source))
            for rd in rds:
                self._merge(rd.track, rd.addr, rd.ok, rd.bad_bytes, rd.source)
            with self.db_lock:
                if cprows:
                    self.db.executemany("insert into copies(pass_id, track, addr, tape_addr, payload, mask, alt, "
                                        "crc_k, crc_x, source) values(?,?,?,?,?,?,?,?,?,?)", cprows)
                self.db.execute("insert into passes(id, kind, track, direction, start_pos, end_pos, t0, t1, capture,"
                                " result, note, head_offset) values(?,?,?,?,?,?,?,?,?,?,?,?)",
                                (pid, kind, track, direction, p0, p1, t0, self.b.now(), cap,
                                 json.dumps({"readings": len(rds), "ok": sum(r.ok for r in rds)}), reason, offset))
                self.db.executemany("insert into readings(pass_id, track, addr, pos, ok, bad, source, quality, "
                                    "missing, counter) values(?,?,?,?,?,?,?,?,?,?)",
                                    [(pid, r.track, r.addr, r.position, int(r.ok), json.dumps(r.bad_bytes),
                                      r.source, float(r.quality), int(r.missing_pulses),
                                      None if math.isnan(getattr(r, "counter", float("nan")))
                                      else float(r.counter)) for r in rds])
                self.db.commit()
            self._watch_quality(kind, track, offset, rds, pid)
            if region is not None:
                region.passes += 1
            for rr in self.regions:
                if rr.track == track and min(p0, p1) <= rr.start and max(p0, p1) >= rr.end:
                    rr.wear += 1
            qs = sorted(r.quality for r in rds if r.ok and r.quality >= 0)
            q_med = qs[len(qs) // 2] if qs else None
            self.emit({"event": "pass", "pass_id": pid, "kind": kind, "track": track, "direction": direction,
                       "readings": len(rds), "ok": sum(r.ok for r in rds), "why": ended, "quality": q_med})
            self.log(f"pass {pid} ({kind}, track {track} {direction}" + (f", offset {offset:+d}" if offset else "")
                     + (f"): not decoded (against the recording direction)" if against else
                        f"): {len(rds)} blocks read, {sum(r.ok for r in rds)} good")
                     + (f", median timing quality {q_med:.0f}" if q_med is not None else "") + f"; ended: {ended}")
            self.last_readings = rds
            note = getattr(self.b, "index_note", "")
            if note:
                self.log(f"track {track}: {note}", "warn")
            if direction == FORWARD and getattr(self.b, "end_side", None) == "EOT":
                self._learn_size(ended_at_eot=p1)
            self._slip_check(rds, track, learn=kind != "first_look")
            self._follow_survey_frame(rds, track)
            if hasattr(self.b, "track_cal"):
                self.track_cal = self.b.track_cal()
            if kind == "survey":            # where each block really is: the reference for later slip checks
                for r in rds:
                    c = getattr(r, "counter", float("nan"))
                    if r.ok and not math.isnan(c):
                        self.seen_at.setdefault((r.track, r.addr), c)
            self._save()
            return len(rds), died

    def _decode(self, cap):
        """The backend's readings of a capture, with 'decoding NN %' detail events while it works."""
        import inspect
        if "progress" not in inspect.signature(self.b.readings).parameters:
            return self.b.readings(cap)
        t0, last = time.time(), [-1]

        def progress(f):
            pct = int(f * 100)
            if pct != last[0]:
                last[0] = pct
                el = time.time() - t0
                eta = f" - about {el / f - el:.0f} s left" if 0.05 < f < 1 else ""
                self.emit({"event": "detail", "text": f"Tape stopped - decoding the capture: {pct} %{eta}"})
        return self.b.readings(cap, progress=progress)

    def _rest_if_needed(self, direction):
        if self.last_motion_end is None:
            return
        need = self.s.min_rest_s
        why = "letting the tape and brake band settle"
        if self.last_direction and direction != self.last_direction:
            need = max(need, self.s.reverse_rest_s)
            why = "longer rest before reversing direction"
        left = need - (self.b.now() - self.last_motion_end)
        last = 0.0
        while left > 0:
            self._check_stop()
            self._check_pause()
            if time.time() - last > 0.2:
                self.emit({"event": "rest", "seconds_left": round(left, 1), "of": need, "why": why})
                last = time.time()
            step = min(1.0, left)
            self.b.sleep(step)
            left -= step
        self.emit({"event": "rest", "seconds_left": 0})

    def _learn_profile(self, track, pts):
        """How far the counter strays from the even block layout along the tape. On 2026-12-27 a second
        cartridge's track 0 ran up to +2,070 counts off the nominal positions two-thirds of the way along and back
        to 0 at EOT - a tape-speed profile (pack radius / belt drive), not slip: the same place on the tape is
        off by the same amount on every pass. Learned once, from the first full surveyed track, as the median
        residual in 32 stretches of tape; tracks the survey has not seen yet are checked against it."""
        pts = [(a, c) for a, c in pts if not math.isnan(c)]
        if len(pts) < 1000:
            return False
        L = self.cart.track_length
        xs = [self.cart.block_position(track, a) for a, _ in pts]
        if max(xs) - min(xs) < 0.8 * (L - self.cart.lead_in):
            return False                                # not a whole track
        bins = {}
        for (a, c), x in zip(pts, xs):
            bins.setdefault(min(31, max(0, int(x / L * 32))), []).append((x, c - x))
        prof = []
        for k in sorted(bins):
            v = sorted(r for _, r in bins[k])
            if len(v) >= 20:
                prof.append([round(sorted(x for x, _ in bins[k])[len(v) // 2], 1), round(v[len(v) // 2], 1)])
        if len(prof) < 8:
            return False
        self.pos_profile = prof
        span = max(r for _, r in prof) - min(r for _, r in prof)
        self.log(f"track {track}: the counter strays up to {span:.0f} counts from the even block layout along the "
                 "tape (tape-speed profile); later tracks are checked against this shape")
        self._save()
        return True

    def _layout(self, track, a):
        """Expected counter position of block a: the nominal layout plus the learned tape-speed profile."""
        x = self.cart.block_position(track, a)
        pr = None       # 2026-12-27: each track has its own shape, so one track's profile does not fit the others
        if not pr:
            return x
        if x <= pr[0][0]:
            return x + pr[0][1]
        if x >= pr[-1][0]:
            return x + pr[-1][1]
        for (x0, r0), (x1, r1) in zip(pr, pr[1:]):
            if x0 <= x <= x1:
                return x + r0 + (r1 - r0) * (x - x0) / (x1 - x0)
        return x

    def _follow_survey_frame(self, rds, track):
        """Keep this session's counter positions in the survey's frame. Re-reads are aimed at where the survey
        saw the blocks (seen_at); if the counter reference for the track differs from the survey session's,
        every window lands beside its block (2026-12-27: track 1 re-reads read ~650 good blocks each, never the
        one they were aimed at). The constant part of (counter now - seen_at) over the good blocks of a pass is
        that difference; slip, the part that grows along the pass, is the slip check's business."""
        if not hasattr(self.b, "shift_cal"):
            return
        res = sorted(getattr(r, "counter") - self.seen_at[(track, r.addr)] for r in rds
                     if r.ok and (track, r.addr) in self.seen_at and not math.isnan(getattr(r, "counter", float("nan"))))
        if len(res) < 50:
            return
        off = res[len(res) // 2]
        if abs(off) >= 2 * self.cart.counts_per_block:
            self.b.shift_cal(track, off)
            self.track_cal = self.b.track_cal()
            self.log(f"track {track}: positions re-referenced by {off:+.0f} counts to where the survey saw the "
                     "blocks")

    def _slip_check(self, rds, track, learn=True):
        """Tape slip shows as the counter drifting against the blocks passing the head. The reference for each
        block is where the survey saw it (seen_at), else the nominal layout. Nominal positions are off after
        rewritten blocks - a block that failed read-after-write is written again further on, shifting every
        later block - so a short re-read pass across such a spot looked like 44 counts of slip on the real
        drive (2026-12-27). Only CRC-good readings count (their block numbers are checked), and each end of
        the pass is the median of several blocks, so one odd reading cannot trip it."""
        pts = [(r.addr, getattr(r, "counter", float("nan"))) for r in rds if r.ok]
        pts = [(a, c) for a, c in pts if not math.isnan(c)]
        if len(pts) < 20:
            return
        seen = [(a, c) for a, c in pts if (track, a) in self.seen_at]
        if len(seen) >= 20:
            pts, ref, basis = seen, (lambda a: self.seen_at[(track, a)]), "where the survey saw them"
        else:
            ref, basis = (lambda a: self.cart.block_position(track, a)), "the nominal layout"
        res = [c - ref(a) for a, c in pts]
        k = max(3, min(10, len(res) // 5))
        med = lambda v: sorted(v)[len(v) // 2]
        span = abs(pts[-1][1] - pts[0][1])
        limit = self.s.slip_limit_counts + self.s.slip_limit_frac * span
        if basis != "where the survey saw them":
            # A track's first read has nothing of its own to compare with, and each track's block spacing is its
            # own: on 2026-12-27 a cartridge's tracks ran -1,840 .. +2,420, +1,310 .. -870 and +1,190 .. -1,870
            # counts off the even layout, each shape repeating within ~50 counts on every pass of that track
            # (track 2 read six times). So the first read of a track becomes its reference, and only a gross
            # mismatch stops it here; slip proper is caught when a track is read again.
            limit = max(limit, self.s.slip_limit_counts + self.s.first_read_limit_frac * span)
        drift = abs(med(res[-k:]) - med(res[:k]))
        learn_at = 20 + 0.01 * span                    # spacing is learned from 1 %, well below the slip limit
        if basis == "the nominal layout" and drift > learn_at and not self.spacing_learned and learn:
            # The nominal spacing is the scratch tape's. A tape written by another drive can be spaced a few
            # percent differently all along (2026-12-27: +2.7 % over a whole track) - a property of the whole
            # cartridge, the same on every track, where slip comes and goes. So the first track's spacing
            # (within spacing_tolerance) becomes this cartridge's; later passes are held to it.
            x0, x1 = med([ref(a) for a, _ in pts[:k]]), med([ref(a) for a, _ in pts[-k:]])
            y0, y1 = med([c for _, c in pts[:k]]), med([c for _, c in pts[-k:]])
            scale = (y1 - y0) / (x1 - x0) if x1 != x0 else 1.0
            if abs(scale - 1) <= self.s.spacing_tolerance:
                old_cpb = self.cart.counts_per_block
                self.cart.counts_per_block = round(old_cpb * scale, 4)
                self.spacing_learned = True
                self.log(f"track {track}: blocks are spaced {scale * 100 - 100:+.1f} % from the nominal layout "
                         f"(tape written by another drive?): this cartridge's spacing is now "
                         f"{self.cart.counts_per_block} counts per block (was {old_cpb}); later passes are "
                         "checked against it", "warn")
                self._save()
                return
        if drift > limit:
            self.log(f"tape slip suspected: counter drifted {drift:.0f} counts against the blocks ({basis}) over "
                     f"{span:.0f} counts of tape (limit {limit:.0f})", "error")
            raise Interlock(f"tape slip suspected: counter drifted {drift:.0f} counts over {span:.0f} counts of "
                            "tape")

    # ------------------------------------------------------------------ queries
    def _need_cart(self):
        if not self.cart or not self.drive_ready:
            raise Interlock("run setup first" + (" - it is needed once each time the app starts (the drive may have "
                                                 "been switched off or the cartridge changed)" if self.cart else ""))

    def _region_by_id(self, rid):
        return next((r for r in self.regions if r.id == rid), None)

    def _unrecovered(self, r: Region, snap=None):
        snap = snap if snap is not None else self._snapshot()
        return sum(1 for a in r.addrs if snap.get((r.track, a)) == BAD)

    def _snapshot(self):
        with self.blocks_lock:
            return {k: v["state"] for k, v in self.blocks.items()}

    def estimate(self):
        """Rough remaining time in drive seconds for the survey and for the plan (for display only)."""
        out = {"survey_s": None, "plan_s": None}
        if not self.cart:
            return out
        rest = max(self.s.min_rest_s, self.s.reverse_rest_s)
        left = [t for t in range(self.cart.tracks) if t not in self.track_done and t not in self.track_blank]
        out["survey_s"] = len(left) * (self.cart.track_length / COUNTS_PER_S + rest)
        pos, last_dir, total = None, None, 0.0
        L = self.cart.track_length
        for st in self.plan:
            if st["status"] != "pending":
                continue
            if st.get("kind") == "track":
                start = -120.0 if st["direction"] == FORWARD else float(L - 100)
                finish = float(L) if st["direction"] == FORWARD else -120.0
                travel = L + (abs(pos - start) if pos is not None else 0)
                total += travel / COUNTS_PER_S + 2 * self.s.min_rest_s
                if last_dir and last_dir != st["direction"]:
                    total += self.s.reverse_rest_s - self.s.min_rest_s
                pos, last_dir = finish, st["direction"]
                continue
            lo = max(self.s.end_zone_counts, st["start"] - self.s.reread_runup_counts)
            hi = min(L - self.s.end_zone_counts, st["end"] + self.s.reread_runup_counts)
            stage, finish = (lo, hi + self.s.reread_margin_counts) if st["direction"] == FORWARD else \
                (hi, lo - self.s.reread_margin_counts)
            p0 = pos if pos is not None else stage
            travel = abs(finish - stage) + (0 if self._on_the_way(p0, stage, st["direction"]) else abs(p0 - stage))
            total += travel / COUNTS_PER_S + 2 * self.s.min_rest_s
            if last_dir and last_dir != st["direction"]:
                total += self.s.reverse_rest_s - self.s.min_rest_s
            pos, last_dir = finish, st["direction"]
        out["plan_s"] = total
        return out

    def summary(self):
        counts = {n: 0 for n in STATE_NAMES.values()}
        for st in self._snapshot().values():
            counts[STATE_NAMES[st]] += 1
        return {"state": self.state, "blocks": counts, "passes": self.pass_count,
                "tracks_done": sorted(self.track_done), "tracks_blank": sorted(self.track_blank),
                "regions": len(self.regions),
                "has_cartridge": self.cart is not None and self.drive_ready,
                "slip_lock": self.slip_lock, "interrupted": self.interrupted,
                "capabilities": self.b.capabilities(),
                "eta": self.estimate(), "project": self.dir,
                "survey_complete": bool(self.cart) and all(t in self.track_done or t in self.track_blank
                                                           for t in range(self.cart.tracks)),
                "plan_total": len(self.plan),
                "plan_pending": sum(1 for p in self.plan if p["status"] == "pending"),
                "condition": self.condition if self.condition and not self.condition.get("acked") else None,
                "first_look": self.first_look_result, "plan_cost": self.plan_cost,
                "unrecovered": sum(1 for st in self._snapshot().values() if st == BAD)}

    def map_data(self, quality: bool = False):
        """Run-length encoded block states per track for the GUI (and the timing-quality layer if asked)."""
        if not self.cart:
            return {"cartridge": None}
        snap = self._snapshot()
        with self.blocks_lock:
            for k in [k for k, b in self.blocks.items() if b.get("doubtful") and b["state"] == UNREAD]:
                snap.pop(k, None)             # not real blocks (_trim_wild): not drawn
        by_track = {}
        for (tr, a) in snap:                           # one pass over the blocks, not one per track
            by_track.setdefault(tr, []).append(a)
        rows = []
        for t in range(self.cart.tracks):
            if t in self.track_blank:
                rows.append([[0, self.cart.blocks_per_track, BLANK]])
                continue
            addrs = sorted(by_track.get(t, ()))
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
                "regions": [r.to_dict() for r in self.regions], "plan": self.plan, "summary": self.summary(),
                "alignment": self.alignment, **({"quality": self._quality_layer()} if quality else {})}
