"""Real TDC 4100 backend: service port (tools/svcport.py), SCSI via mt/dd, FX2 analyzer via sigrok-cli,
decoding via qicflux. EXPERIMENTAL: assembled from the pieces proven by hand on 2026-12-11 and -14.

Head offset (2026-12-14): the firmware's own routines, called over the service port ($D7): $7A59 sets the
offset ($3711 = A * $3714 sixteenths of a step), $7ACF re-seeks the track with it applied. Offsets are in
firmware units (QIC-120: 38/16 = 2.375 steps) and capped at +/-4, the firmware's own read-retry range;
wider offsets read the neighbour track on a full tape.

End of a pass: the drive stops by itself at BOT/EOT (zone checks in $71FD/$71B6). moving() notices the
position counter standing still and ends the pass, so whole-track passes need no stop point.

Position: the engine works in its own coordinates (counts from BOT, -120 at BOT, Cartridge.block_position).
The drive's counter $3563 is referenced to them at BOT after the prime rewind, and again from the blocks of
the next forward pass that starts at an end of the tape. Every poll during a capture records (capture size
in samples, counter), so each decoded block gets the counter value of the moment it passed the head - the
input of the engine's slip check.
"""
from __future__ import annotations

import glob
import os
import shutil
import signal
import subprocess
import sys
import time
from typing import List, Optional

from .drive import FORWARD, REVERSE, Cartridge, DriveBackend, DriveError, Reading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, ".."))

# RAM addresses and routines differ per firmware revision: tools/drive_profiles.py (07:08 TDC 4100, 09:38 SLR5)
OFFSET_LIMIT = 4           # firmware units; the drive's own retries use 0,0,-4,-4,+4,+4
FORMATS = {14: "QIC-120", 17: "QIC-150"}   # last track index ($3713) after the drive identified the cartridge
BOT_POS = -120.0           # engine coordinate of BOT
STALL_S = 1.0              # counter unchanged this long while moving -> the drive stopped (BOT/EOT)
MAX_ADDR = 1 << 20         # block number field: 20 bits
MAX_PER_TRACK = 65536
CAL_LIMIT = 2000           # counts: largest believable re-reference of the counter to the blocks      # no QIC track holds more blocks than this
TEAR_LIMIT = 60            # counts two back-to-back counter reads may differ (~590 counts/s at read speed)
MAX_MOTION_S = 150.0       # no single motion runs longer (a whole track is ~70 s at read speed)
SETTLE_S = 3.0             # seconds of capture before the serial port is reopened (see svcport.Port.release)
MIN_FREE_TMP = 2.5e9        # bytes free needed in capture_tmp (a whole track at 16 MHz is ~1.2 GB), else the project
MIN_FREE = 3e9             # bytes free needed to start a capture (~16 MB/s at 16 MHz)


def index_blocks(blocks, track, base, top=None, from_start=False):
    """Tape block numbers -> position within the track. QIC-120 numbers blocks on across tracks (2026-12-27:
    track 0 held 1..17,163; track 1's numbers ran past that), while the app works per track.

    base[track] is the tape number just before the track's first block. It is learned once and then kept:
    from the lowest CRC-good number of a pass that started at the track's own start (from_start), else from the
    highest good number seen on the track before (top[track - 1]). Track 0 counts from 0. top[track] is kept up
    to date with the highest good number seen on each track.
    The header's track field (B0) must match the head's track, unless most good blocks disagree (then B0 is not
    a track number on this tape and is ignored). Failed blocks outside the track's plausible range are dropped:
    their numbers are not checked by anything. Returns (blocks with .addr converted, note)."""
    top = {} if top is None else top
    good = [b for b in blocks if b.crc_ok]
    on_track = [b for b in good if b.track == track]
    use_b0 = len(on_track) * 2 >= len(good)
    notes = []
    if good and not use_b0:
        notes.append(f"header track field disagrees on {len(good) - len(on_track)} of {len(good)} good blocks"
                     " - ignored")
    elif len(on_track) < len(good):
        notes.append(f"{len(good) - len(on_track)} good block(s) from another track dropped (head between tracks?)")
    ref = on_track if use_b0 else good
    if track not in base:
        if track == 0:
            base[0] = 0
        elif from_start and ref:
            lowest = min(b.addr for b in ref) - 1
            prev = top.get(track - 1)
            if prev is not None and abs(lowest - prev) > 64:
                # 2026-12-27: a track's numbering came out ~8,000 below where the previous track ended (a stray
                # low-numbered block, or a dropout at the start): the previous track's end is the better anchor
                base[track] = prev
                notes.append(f"track {track}: lowest good block {lowest + 1} does not follow track {track - 1}'s "
                             f"last block {prev} - numbering anchored to track {track - 1}")
            else:
                base[track] = lowest
                if prev is not None and prev != lowest:
                    notes.append(f"track {track} starts at tape block {lowest + 1}; track {track - 1} ended at "
                                 f"{prev} as far as read")
        elif top.get(track - 1) is not None:
            base[track] = top[track - 1]
        else:
            notes.append("block numbering of this track not known yet - read it from its start first")
            return [], "; ".join(notes)
    b0 = base[track]
    out = []
    for b in blocks:
        if b.crc_ok and use_b0 and b.track != track:
            continue
        i = b.addr - b0
        if not 0 <= i < MAX_PER_TRACK:
            continue
        if b.crc_ok:
            top[track] = max(top.get(track, -1), b.addr)
        b.addr = i
        out.append(b)
    return out, "; ".join(notes)


class RealDrive(DriveBackend):
    def __init__(self, port="/dev/ttyUSB0", tape="/dev/nst0", rate="16m", fmt=None, capture_tmp=None):
        self.port_name, self.tape, self.rate, self.fmt = port, tape, rate, fmt
        # capture_tmp (e.g. /dev/shm): sigrok writes the capture there (RAM) and it is moved into the project
        # after the motion, so a disk write stall cannot hold up the USB transfers (2026-12-28, dropouts)
        self.capture_tmp = capture_tmp
        self.live_path = None
        self.p = None
        self.sig: Optional[subprocess.Popen] = None
        self.capture_path = None
        self.direction = None
        self.capture_dirs = {}
        self.samples = []            # (capture size in samples, raw counter) during capture
        self.capture_samples = {}    # capture path -> samples
        self.capture_ref = {}        # capture path -> True if that motion started at BOT/EOT
        self.head_offset = 0
        self._unit = None
        self.cal = {}                # track -> raw counter minus engine position ("bot": from the BOT rewind)
        self.track_base = {}         # track -> tape block number just before its first block (saved by the engine)
        self.track_top = {}          # track -> highest good tape block number seen on it (saved by the engine)
        self.learned = None          # the engine's Cartridge once set up
        self.index_note = ""
        self.cur_track = 0
        self.at_end = False          # tape is standing at BOT/EOT (after the prime or a drive-stopped pass)
        self.end_side = None         # "BOT" / "EOT" while standing there
        self.ended = None            # why the last motion ended, when the drive ended it
        self._last = (0.0, None)     # (time, raw counter) of the last poll
        self._changed_at = 0.0       # time of the last real counter read that differed from the one before

    # --- helpers
    def _sudo(self, *cmd):
        """mt/dd on the tape device: directly when this user may open it (member of the tape group), otherwise
        through `sudo -n` (needs a sudo rule; scripts/install_qicrecover.sh sets up the group instead)."""
        direct = os.access(self.tape, os.R_OK | os.W_OK)
        return subprocess.run(list(cmd) if direct else ["sudo", "-n", *cmd], capture_output=True, text=True)

    def _peek32_once(self, addr):
        v = 0
        for i in range(4):
            v = (v << 8) | self.p.peek(addr + i)
        return v - (1 << 32) if v & 0x80000000 else v

    def _peek32(self, addr):
        """A 32-bit counter read byte by byte can tear while it counts (2026-12-14: 2678, 2561, 2958 - a carry
        between the byte reads). Two reads ~16 ms apart agree within a few counts; if not, a third decides."""
        a = self._peek32_once(addr)
        b = self._peek32_once(addr)
        if abs(b - a) <= TEAR_LIMIT:
            return b
        c = self._peek32_once(addr)
        return sorted((a, b, c))[1]

    # --- API
    def open(self):
        import svcport
        self.p = svcport.Port(self.port_name, 19200, 0.5, False)
        r = self.p.unlock()
        if r[:1] != b"\x00":
            raise DriveError(f"service port did not unlock (reply {r.hex() or 'none'})")
        try:
            self.a = self.p.prof
        except KeyError as e:
            raise DriveError(str(e))
        return {"backend": "real", "port": f"{self.port_name} unlocked", "tape": self.tape,
                "drive": f"{self.a['name']}"}

    def close(self):
        try:
            self.stop()
            if self.p and self.head_offset:
                self.seek_track(self.track(), 0)      # leave the head on the track centre
        finally:
            if self.sig and self.sig.poll() is None:
                self.sig.send_signal(signal.SIGINT)

    def cartridge(self):
        last = self.p.peek(self.a["last_track"])
        fmt = FORMATS.get(last)
        if fmt is None:
            raise DriveError(f"the drive reports last track index {last}: cartridge not identified, or a format "
                             f"this app does not handle yet (known: "
                             + ", ".join(f"{v} = {k}" for k, v in FORMATS.items()) + ")")
        if self.fmt and self.fmt != fmt:
            raise DriveError(f"the drive identified the cartridge as {fmt}, not {self.fmt}")
        self.fmt = fmt
        lc = getattr(self, "learned", None)          # the engine's cartridge, with what it learned from the tape
        if lc is not None and (lc.format, lc.tracks) == (fmt, last + 1):
            return lc
        return Cartridge(format=fmt, tracks=last + 1, blocks_per_track=16000,
                         track_length=int(2 * 860 + 16000 * 2.68), lead_in=860, counts_per_block=2.68)

    # --- the drive's own read retries (SCSI Error Recovery mode page 01h; not saved: back to 24 at power-up) ---
    def _sg_devices(self):
        """The tape device, then the drive's SCSI generic device (/dev/sgN). SG_IO through the st device needs
        root on Linux (2026-12-27: "do_scsi_pt: Operation not permitted"); the sg device may not."""
        devs = [self.tape]
        name = os.path.basename(self.tape).lstrip("n")            # nst0 -> st0
        for d in glob.glob(f"/sys/class/scsi_tape/{name}/device/scsi_generic/sg*"):
            devs.append("/dev/" + os.path.basename(d))
        return devs

    def _sg(self, *args):
        """sg_raw ARGS... DEVICE CDB...: args holds '{dev}' where the device goes. Tries each device directly,
        then with sudo -n. Returns the first success, or the last failure."""
        r = None
        try:
            for sudo in ([], ["sudo", "-n"]):
                for dev in self._sg_devices():
                    cmd = sudo + ["sg_raw"] + [dev if a == "{dev}" else a for a in args]
                    r = subprocess.run(cmd, capture_output=True, text=True)
                    if r.returncode == 0:
                        self.sg_route = " ".join(sudo + [dev])
                        return r
        except FileNotFoundError:
            raise DriveError("sg_raw not found: install sg3-utils (sudo apt install sg3-utils, or rerun "
                             "scripts/install_qicrecover.sh)")
        return r

    def read_retries(self):
        """The drive's current read retry count, or None if it cannot be read. Also notes the cartridge's
        write-protect state from the same reply (mode parameter header byte 2, bit 7) in self.write_protected."""
        import tempfile
        fd, out = tempfile.mkstemp()
        os.close(fd)
        try:                              # MODE SENSE(6), page 01h, up to 32 bytes
            r = self._sg("-r", "32", "-o", out, "{dev}", "1a", "00", "01", "00", "20", "00")
            data = open(out, "rb").read()
        finally:
            os.remove(out)
        if r.returncode or len(data) < 8:
            return None
        self.write_protected = bool(data[2] & 0x80)   # 2026-12-27: 0x92 with the SAFE switch set
        i = 4 + data[3]                   # header, then block descriptors
        if len(data) < i + 4 or data[i] & 0x3F != 0x01:
            return None
        return data[i + 3]

    def set_read_retries(self, n=1):
        """MODE SELECT(6) page 01h: TB+EER, n read retries, 16 write retries (as scripts/set_read_retries.sh)."""
        import tempfile
        fd, f = tempfile.mkstemp()
        os.write(fd, bytes([0, 0, 0x10, 0, 0x01, 0x0A, 0x28, n, 0, 0, 0, 0, 0x10, 0, 0, 0]))
        os.close(fd)
        try:
            return self._sg("-s", "16", "-i", f, "{dev}", "15", "10", "00", "00", "10", "00")
        finally:
            os.remove(f)

    def ensure_one_retry(self):
        """Fail closed: the prime read happens only with the drive's read retries at 1, so a weak spot at the
        start cannot set off the drive's stop / back up / re-read cycles."""
        cur = self.read_retries()
        if cur != 1:
            r = self.set_read_retries(1)
            cur = self.read_retries()
            if cur != 1:
                err = (r.stderr or "").strip().splitlines()[-1:] if r is not None else []
                raise DriveError("could not set the drive's read retries to 1 (now "
                                 + ("unknown" if cur is None else str(cur)) + (f": {err[0]}" if err else "")
                                 + "). Run scripts/set_read_retries.sh 1 in a terminal, then Setup again. "
                                 "The tape was not moved.")
        return ("drive read retries: 1 (until the drive is switched off)"
                + (f" - via {self.sg_route}" if getattr(self, "sg_route", None) else ""))

    def prime(self):
        note = self.ensure_one_retry()
        for _ in range(2):
            # the first MODE SENSE after the drive is opened can report "not write-protected" for a cartridge
            # that is set to SAFE (2026-12-29 and 2027-01-01: Setup failed once, then worked unchanged): ask again
            # before refusing. Fail closed still: only a reply that says write-protected lets Setup go on.
            if getattr(self, "write_protected", None) is not False:
                break
            time.sleep(1.0)
            self._sg("-r", "0", "{dev}", "00", "00", "00", "00", "00", "00")      # TEST UNIT READY
            self.read_retries()
        if getattr(self, "write_protected", None) is False:
            raise DriveError("the drive reports the cartridge is NOT write-protected: set its switch to SAFE, "
                             "reinsert it and run Setup again. The tape was not moved.")
        note += "; the drive confirms the cartridge is write-protected"
        for cmd in (["mt", "-f", self.tape, "rewind"],
                    ["dd", f"if={self.tape}", "of=/dev/null", "bs=512", "count=1"],
                    ["mt", "-f", self.tape, "rewind"]):
            r = self._sudo(*cmd)
            if cmd[0] == "dd":
                read_note = ("prime read OK" if not r.returncode else
                             "prime read failed: " + (r.stderr.strip().splitlines() or ["(no message)"])[0])
            if r.returncode and cmd[0] == "mt":
                if not os.path.exists(self.tape):
                    hint = (f" ({self.tape} does not exist: the drive was probably switched on after the PC started. "
                            "Rescan the SCSI bus: echo \"- - -\" | sudo tee /sys/class/scsi_host/host*/scan)")
                elif not os.access(self.tape, os.R_OK | os.W_OK):
                    hint = f" (no access to {self.tape}: join the tape group - scripts/install_qicrecover.sh - and log in again)"
                else:
                    hint = ""
                raise DriveError(f"{' '.join(cmd)} failed: {r.stderr.strip()}{hint}")
        sf, sn = self.a["speed_fmt"], self.a["speed_now"]
        fmt, cur = self.p.peek(sf), self.p.peek(sn)
        lo, hi = self.a["speed_range"]
        if self.a.get("prime_speed") == "drive":
            # SLR5 09:38 (2026-12-28): the drive's own read attempts on the COBOL cartridge ran at index 12 while
            # $2060 said 14; at 14 the forward track read but the reverse track decoded at quality ~2, at 12 it
            # read at ~20 (tools/reverse_offset_sweep.py --speeds 12 14). Keep what the drive chose for its read.
            if not lo <= cur <= hi:
                raise DriveError(f"after the prime read the drive's start speed is {cur}, not a read speed "
                                 f"({lo}..{hi}) - the drive has not set itself up for this cartridge ({read_note}). "
                                 "The tape is at BOT and was not moved otherwise.")
            note += f"; {read_note}; read speed {cur}, as the drive chose it (cartridge byte: {fmt})"
        else:
            if fmt != cur and lo <= fmt <= hi:
                # 2026-12-27, a QIC-120 cartridge at speed index 6 (bit cell 693 ns, the scratch tape: 5): with the
                # drive's retries at 1 its one-block read failed and $2880 stayed at the previous cartridge's 5.
                # Writing $205E into $2880 (the one-byte poke of `svcport.py speed fix`) was all it took: an 8 s
                # pass from BOT then decoded 2,056 of 2,059 blocks.
                r = self.p.command(0xC0, bytes([sn & 0xFF, sn >> 8, fmt]), 1)
                cur = self.p.peek(sn)
                note += (f"; {read_note}, so the start speed was set to this cartridge's {fmt} through the service "
                         f"port (reply {r.hex() or 'none'})")
            if fmt != cur:
                raise DriveError(f"after the prime read the drive's start speed is {cur} but this cartridge reads at "
                                 f"{fmt}, so the drive has not set itself up for this cartridge ({read_note}). "
                                 "The tape is at BOT and was not moved otherwise.")
        self.cal = {"bot": self._peek32(self.a["pos"]) - BOT_POS}     # at BOT after the rewind
        self.at_end, self.end_side = True, "BOT"
        self.cur_track = self.p.peek(self.a["track"])
        self._unit = None                                 # re-read the offset unit for this cartridge
        return note

    def capabilities(self):
        # slow jog needs a tested slower speed index; slip check needs the counter recorded during motion.
        if self._unit is None and self.p:
            u = self.p.peek(self.a["offset_unit"])
            self._unit = u if 8 <= u <= 64 else 0          # sixteenths of a step; 0 before a cartridge is known
        # read_against_direction: on 2026-12-27 every pass that ran against track 1's recording direction decoded
        # 0 blocks, so re-reads go in the track's own direction only
        caps = {"jog": True, "slow_jog": False, "slip_check": True, "read_against_direction": False,
                "verify_combined": True}
        if self._unit:
            caps.update(head_offset_steps=OFFSET_LIMIT, head_offset_step=2, head_offset_unit="unit",
                        head_offset_unit_steps=self._unit / 16)
        else:
            caps["head_offset_steps"] = 0
        return caps

    def jog(self, direction, seconds):
        self.move(direction)
        try:
            time.sleep(max(0.0, min(2.0, seconds)))
        finally:
            self.stop()

    def seek_track(self, track, offset=0):
        import svcport
        if self.direction is not None:
            raise DriveError("head move refused: the tape is moving")
        offset = int(offset)
        if abs(offset) > OFFSET_LIMIT:
            raise DriveError(f"head offset {offset:+d} outside +/-{OFFSET_LIMIT} units")
        st = svcport.head_status(self.p, quiet=True)
        if not 0 <= track <= st["last_track"]:
            raise DriveError(f"track {track} outside 0..{st['last_track']}")
        if st["track"] == track and st["offset_16ths"] == offset * st["unit_16ths"] and \
                st["stepper"] == st["expected"]:
            self.head_offset, self.cur_track = offset, track
            return                                          # already there
        odd = svcport.odd_flags(st["flags"], self.a)
        if odd:
            raise DriveError(f"drive flags change the seek path ({odd}); head not moved")
        self.p.call(self.a["set_offset"], 1, a=offset & 0xFF)   # head offset = offset * unit
        self.p.call(self.a["seek"], 1, a=track)                 # re-seek with the offset applied
        t0 = time.time()
        while True:                                         # calls run deferred: wait for the stepper
            st = svcport.head_status(self.p, quiet=True)
            if st["stepper"] == st["expected"] == st["target"] and \
                    st["offset_16ths"] == offset * st["unit_16ths"]:
                break
            if time.time() - t0 > 3:
                raise DriveError(f"head did not reach step {st['expected']} (at {st['stepper']}, "
                                 f"target {st['target']}, offset {st['offset_16ths']}/16)")
            time.sleep(0.1)
        self.head_offset = offset
        self.cur_track = track

    def track(self):
        return self.p.peek(self.a["track"])

    def _raw(self):
        """Counter now; while a capture runs, also record (samples written, counter) for the slip check."""
        now = time.time()
        if now - self._last[0] < 0.05 and self._last[1] is not None:
            return self._last[1]
        raw = self._peek32(self.a["pos"])
        now = time.time()                  # a read can take long: the drive ignores the port ~30 s at BOT
        live = self.live_path or self.capture_path
        if self.sig is not None and live and os.path.exists(live):
            # third field: taken while the tape runs at speed (only those are used to time blocks)
            self.samples.append((os.path.getsize(live), raw, self.direction is not None))
        if raw != self._last[1]:
            self._changed_at = now         # change tracking on real reads only (not the 50 ms cache)
        self._last = (now, raw)
        return raw

    def shift_cal(self, track, counts):
        """Move this track's counter reference by `counts` (positions on it then read `counts` lower)."""
        self.cal[track] = self._cal(track) + counts

    def track_cal(self):
        """Per-track references relative to this session's BOT reference, to carry into later sessions."""
        b = self.cal.get("bot", 0.0)
        return {t: v - b for t, v in self.cal.items() if t != "bot"}

    def set_track_cal(self, rel):
        b = self.cal.get("bot", 0.0)
        for t, v in rel.items():
            self.cal[int(t)] = b + v

    def _cal(self, track=None):
        t = self.cur_track if track is None else track
        return self.cal.get(t, self.cal.get("bot", 0.0))

    def position(self):
        return float(self._raw() - self._cal())

    def moving(self):
        """The motion we started, or None once it ended - including when the drive stopped by itself at
        BOT/EOT (counter standing still) or the motion ran implausibly long."""
        if self.direction is None:
            return None
        self._raw()
        now = time.time()
        if now - self._changed_at > STALL_S:
            side = "EOT" if self.direction == FORWARD else "BOT"
            self.ended = "drive stopped at " + side
            self.stop()
            self.at_end, self.end_side = True, side
            return None
        if now - self.move_t0 > MAX_MOTION_S:
            self.ended = f"stopped after {MAX_MOTION_S:.0f} s (longer than any pass should take)"
            self.stop()
            return None
        return self.direction

    def start_capture(self, path):
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free
        if free < MIN_FREE:
            raise DriveError(f"only {free / 1e9:.1f} GB free for captures (need {MIN_FREE / 1e9:.0f} GB; a whole "
                             "track at 16 MHz is about 1.5 GB)")
        self.cap_path = path
        self.capture_path = path
        live = path
        if self.capture_tmp:
            try:
                if shutil.disk_usage(self.capture_tmp).free >= MIN_FREE_TMP:
                    live = os.path.join(self.capture_tmp, os.path.basename(path))
            except OSError:
                pass
        self.live_path = live
        with open(path + ".rate", "w") as f:      # the sample rate of this capture, for every later decode
            f.write(f"{float(self.rate.rstrip('m')) * 1e6:.0f}\n")
        log = path + ".log"                   # sigrok-cli's messages (a pipe nobody reads could stall it)
        if self.p:
            self.p.release()                 # serial port closed while the analyzer starts (svcport.Port.release)
        try:
            self._launch_sigrok(live, log)
            # keep the port closed until the capture has run a while: the dropouts came ~1.5 s after the start,
            # and opening the port 3 s into a capture was harmless (2026-12-27)
            sr = float(self.rate.rstrip("m")) * 1e6
            t0 = time.time()
            while os.path.getsize(live) < SETTLE_S * sr and time.time() - t0 < SETTLE_S + 5:
                if self.sig.poll() is not None:
                    self._capture_failed(live, log, self.sig.poll())
                time.sleep(0.1)
        finally:
            if self.p:
                r = self.p.reclaim()
                if r[:1] != b"\x00":
                    self.stop_capture()
                    raise DriveError(f"service port did not answer after reopening it (reply {r.hex() or 'none'})")

    def _launch_sigrok(self, path, log):
        with open(log, "wb") as lf:
            self.sig = subprocess.Popen(
                ["sigrok-cli", "-l", "3", "-d", "fx2lafw", "--config", f"samplerate={self.rate}", "--channels",
                 "D0,D1,D2,D3,D4", "--continuous", "-O", "binary", "-o", path],
                # stdin: a pipe kept open for the whole capture. With /dev/null sigrok-cli exited at once
                # (exit 0, no data) - in continuous mode it seems to take end-of-input as "stop".
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=lf, start_new_session=True)
        t0 = self.cap_t0 = time.time()
        while time.time() - t0 < 10:
            if os.path.exists(path) and os.path.getsize(path) > 8_000_000:
                self.samples = []
                return
            if self.sig.poll() is not None:
                break
            time.sleep(0.1)
        self._capture_failed(path, log, self.sig.poll())

    def _capture_failed(self, path, log, rc):
        self.stop_capture()
        try:
            msg = open(log, errors="replace").read().strip().splitlines()[-4:]
        except OSError:
            msg = []
        size = os.path.getsize(path) if os.path.exists(path) else 0
        why = " / ".join(msg) if msg else ("no output" if rc is not None else "still running, no data")
        hint = ""
        if any(k in " ".join(msg).lower() for k in ("permission", "access", "libusb_open")):
            hint = " - no USB access: join the plugdev group (scripts/install_qicrecover.sh) and log in again"
        elif not msg and rc is not None:
            hint = " - is the analyzer plugged in? `sigrok-cli --scan` should list fx2lafw"
        raise DriveError(f"analyzer did not start streaming (sigrok-cli exit {rc}, {size} bytes): {why}{hint}")

    def capture_alive(self):
        return self.sig is not None and self.sig.poll() is None

    def capture_problem(self):
        """Why the capture ended, for the safety-stop message: exit code, run time, size, last log lines."""
        if self.sig is None or self.sig.poll() is None:
            return ""
        path = self.capture_path or ""
        live = self.live_path or path
        size = os.path.getsize(live) if os.path.exists(live) else 0
        secs = time.time() - getattr(self, "cap_t0", time.time())
        try:
            tail = [l for l in open(path + ".log", errors="replace").read().splitlines() if l.strip()][-3:]
        except OSError:
            tail = []
        sr = float(self.rate.rstrip("m")) * 1e6
        return (f"sigrok-cli exit {self.sig.returncode} after {secs:.0f} s, {size / 1e6:.0f} MB "
                f"(= {size / sr:.0f} s of samples)" + (": " + " / ".join(tail) if tail else ", no messages"))

    def stop_capture(self):
        if self.sig and self.sig.poll() is None:
            self.sig.send_signal(signal.SIGINT)
            try:
                self.sig.wait(10)
            except subprocess.TimeoutExpired:
                self.sig.kill()
        if self.sig and self.sig.stdin:
            try:
                self.sig.stdin.close()
            except OSError:
                pass
        self.sig = None
        self.cap_path = None
        live, self.live_path = self.live_path, None
        if live and self.capture_path and live != self.capture_path and os.path.exists(live):
            shutil.move(live, self.capture_path)      # RAM -> project folder (a few seconds per GB)
        return self.capture_path

    def move(self, direction):
        if self.end_side == ("EOT" if direction == FORWARD else "BOT"):
            # already standing at that end (the drive refuses to start into it): a zero-length motion
            self.ended = f"already at {self.end_side}"
            self.direction = None
            return
        code = 0x40 if direction == FORWARD else 0x41
        r = self._slow_xfer(code)
        if r != b"\x00":
            self.stop()
            raise DriveError(f"motion command refused (reply {r.hex() or 'none'})")
        self.direction = direction
        cap = getattr(self, "cap_path", None)
        self.capture_dirs[cap] = direction
        self.capture_ref[cap] = self.at_end
        self.capture_samples[cap] = self.samples
        self.at_end, self.end_side, self.ended = False, None, None
        self.move_t0 = self._changed_at = time.time()
        self._last = (0.0, None)
        self._raw()                                       # first sample: where the motion starts

    def stop(self):
        if self.p:
            if self.direction is not None and self.sig is not None:
                self._last = (0.0, None)
                self._raw()               # last at-speed sample: the stop below gives no readings until halted
            self._slow_xfer(0x42)
        self.direction = None

    def _slow_xfer(self, code):
        """Motion commands run deferred and answer once the tape is at speed / stopped: up to 15 s. The port's
        normal 0.5 s timeout is put back afterwards - 2026-12-28 (SLR5) a counter peek left at 15 s took
        30.5 s at BOT instead of recovering in about a second."""
        old = self.p.s.timeout
        self.p.s.timeout = 15
        try:
            return self.p.xfer(bytes([code]), 1)
        finally:
            self.p.s.timeout = old

    def sleep(self, seconds):
        time.sleep(seconds)

    def now(self):
        return time.time()

    def readings(self, capture, progress=None) -> List[Reading]:
        from qicflux import formats as F
        from qicflux.fluxio import open_flux
        from qicflux.pipeline import decode_capture
        fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150, "QIC-525": F.QIC525}.get(self.fmt, F.QIC120)
        from .export import capture_rate
        sr = capture_rate(capture, float(self.rate.rstrip("m")) * 1e6)
        d = self.capture_dirs.get(capture)
        rev = d is not None and d != self.cartridge().direction(self.track())
        blocks = decode_capture(open_flux(capture, samplerate=sr, channel=0, edges="rising"), fmt,
                                capture=capture, reverse=rev, log=lambda *a: None, progress=progress)
        cart = self.cartridge()
        track = self.track()
        # block numbers are 20-bit and run on across tracks: convert to the position within this track
        start = cart.direction(track) == self.capture_dirs.get(capture) and bool(self.capture_ref.get(capture))
        blocks, self.index_note = index_blocks([b for b in blocks if 0 <= b.addr < MAX_ADDR], track,
                                               self.track_base, self.track_top, from_start=start)
        counter = self._block_counters(capture, blocks, rev)
        if counter is not None and self.capture_ref.get(capture) and not rev:
            # first pass from an end of the tape: reference the counter to the blocks themselves
            import numpy as np
            good = [i for i, b in enumerate(blocks) if b.crc_ok and not np.isnan(counter[i])]
            if len(good) >= 100:
                res = [counter[i] - cart.block_position(track, blocks[i].addr) for i in good]
                new_cal = float(np.median(res))
                # the ends of the tape tie the counter down to a few hundred counts; a larger shift means the
                # block numbers are not what we think (2026-12-27: track 1 shifted by ~50,000) - keep the old one
                if abs(new_cal - self._cal(track)) <= CAL_LIMIT:
                    self.cal[track] = new_cal
                else:
                    self.index_note = (self.index_note + "; " if self.index_note else "") + (
                        f"counter re-reference refused: shift {new_cal - self._cal(track):+.0f} counts")
        out = []
        base = self.track_base.get(track, 0)
        for i, b in enumerate(blocks):
            bad = [i for i, m in enumerate(b.mask) if m] if not b.crc_ok else []
            c = float("nan") if counter is None else float(counter[i] - self._cal(track))
            # a failed read keeps its bytes: the engine checks combined reads with the export's CRC search
            # (2027-01-01: two blocks shown as "recovered, reads combined" did not survive the export)
            cp = None if b.crc_ok or not b.payload else {
                "tape_addr": base + b.addr, "payload": bytes(b.payload), "mask": bytes(b.mask),
                "alt": [(bytes(p), bytes(m)) for p, m in (b.alt or [])], "crc_kx": tuple(b.crc_kx)}
            out.append(Reading(track=track, addr=b.addr, position=c, ok=bool(b.crc_ok),
                               bad_bytes=bad or ([] if b.crc_ok else list(range(16))), source=b.source,
                               quality=float(b.quality), missing_pulses=int(b.violations), counter=c, copy=cp))
        return out

    def _block_counters(self, capture, blocks, rev):
        """Raw counter at each block's start, interpolated from (samples written, counter) polls. In a reverse
        decode the ticks are mirrored at the last transition; the file size stands in for it (a constant
        offset at most, which the slip check does not see)."""
        import numpy as np
        smp = [x for x in (self.capture_samples.get(capture) or []) if len(x) < 3 or x[2]]
        if len(smp) < 4 or not blocks:
            return None
        n = np.array([x[0] for x in smp], dtype=float)
        c = np.array([x[1] for x in smp], dtype=float)
        keep = np.concatenate([[True], np.diff(n) > 0])       # size must increase for interp
        n, c = n[keep], c[keep]
        total = os.path.getsize(capture) if os.path.exists(capture) else n[-1]
        ticks = np.array([b.start_tick for b in blocks], dtype=float)
        if rev:
            ticks = total - ticks
        out = np.interp(ticks, n, c)
        # blocks read before the first or after the last at-speed reading (while the tape started or stopped)
        # get no counter value: interpolating across the stop put the last ~25 blocks of every re-read pass
        # up to 50 counts off, which looked like tape slip (2026-12-27, tools/slip_report.py)
        out[(ticks < n[0]) | (ticks > n[-1])] = np.nan
        return out
