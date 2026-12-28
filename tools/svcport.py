#!/usr/bin/env python3
"""TDC 4100 service-port (BRDIN*/BRDOUT*, rear header pins 3/1) client — read-only by default.

Protocol (decoded from firmware rev 07:08, bank 1 $1D71/$1E47, see docs/SERVICE_PORT.md):
  * 68HC11 SCI, 8N1, BAUD=$12 -> E/192 (19,200 baud if E = 3.6864 MHz; unconfirmed, use --baud).
  * After reset the port is LOCKED: the first byte must be $8E, which is itself command $8E "unlock"
    taking 8 argument bytes (the key). Correct key -> reply $00 and the port stays open until $8F or reset.
  * Command byte = group<<5 | index; argument bytes follow; multi-byte values are sent LOW byte first.
  * A command that takes arguments is acknowledged with $00 immediately after the command byte; then the
    arguments are sent and the command replies.
  * Replies: one status byte ($00 = OK; $81 unknown command, $87 bad argument, $85 busy, $82/$92 not
    allowed now, $94 sync expected, $80/$84/$86/$8F serial errors). Data commands send $00 then the data.

Commands used here:
  $8E unlock (8 key bytes)        $8F lock
  $C1 peek current bank (lo, hi)  -> 00, byte
  $D4 peek with bank (lo, hi, bank) -> 00, byte
  $D7 call with bank + registers (lo, hi, bank, Ylo, Yhi, Xlo, Xhi, A, B, CCR-set, CCR-clear)
      -> 00, 8 register bytes, 1 byte.  Used ONLY by the `head` commands, and only for the firmware's own
      head-offset routine ($7A59, A = offset units) and head seek ($7ACF, A = track), both bank 1.
$C4 EEPROM write and the other call variants are not exposed. $8C (switches baud and enters a keyed loader,
probably firmware download) must never be sent.

Head position (bank 1 $7ACF): stepper target = round((table[$3719 + 2*track] + $3711) / 16).  $3711 is a
head offset in 1/16 steps, set by $7A59 as A * $3714 (the drive's own read retries use A = 0,0,-4,-4,+4,+4;
another mode up to +/-9).  $2009 = stepper position now, $0066 = current track.

    python3 tools/svcport.py /dev/ttyUSB0 head status
    python3 tools/svcport.py /dev/ttyUSB0 head offset 4 --yes      # move the head +4 units, tape stopped
    python3 tools/svcport.py /dev/ttyUSB0 head offset 0 --yes      # back to the track centre

    python3 tools/svcport.py /dev/ttyUSB0 unlock
    python3 tools/svcport.py /dev/ttyUSB0 peek FFFE 2 --bank 1      # expect 41 0C (RESET vector)
    python3 tools/svcport.py /dev/ttyUSB0 verify                     # compare flash bytes with the image
    python3 tools/svcport.py /dev/ttyUSB0 dump 2000 2000 ram.bin     # 8 KB external RAM
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drive_profiles  # noqa: E402

KEY = bytes([0x55, 0x00, 0xAA, 0xFF, 0x5F, 0xA0, 0x93, 0x6C])   # wire order
STATUS = {0x00: "OK", 0x81: "unknown command", 0x87: "bad argument", 0x85: "busy (previous command running)",
          0x82: "not allowed while drive busy", 0x92: "not allowed now", 0x94: "sync ($8E) expected",
          0x8A: "not allowed / failed", 0x80: "serial error", 0x84: "serial error", 0x86: "serial error",
          0x8F: "serial error"}
# reading these has side effects (SCI/timer flags, ASIC registers): refused unless --force
REGS = (0x0000, 0x005F)
FWDIR = os.path.join(os.path.dirname(__file__), "..", "data", "firmware")


class Port:
    def __init__(self, dev, baud, timeout, log):
        import serial
        self.s = serial.Serial(dev, baud, bytesize=8, parity="N", stopbits=1, timeout=timeout)
        # FTDI adapters hold received bytes up to 16 ms; 1 ms makes each command ~3 ms instead of ~32 ms
        lt = f"/sys/bus/usb-serial/devices/{os.path.basename(dev)}/latency_timer"
        try:
            if int(open(lt).read()) > 1:
                print(f"tip: echo 1 | sudo tee {lt}   (faster dumps)", file=sys.stderr)
        except (OSError, ValueError):
            pass
        self.log = log
        self.recovered = 0
        self._prof = None
        self.rev = None
        time.sleep(0.1)
        self.s.reset_input_buffer()

    def release(self):
        """Close the serial port for a moment. 2026-12-27: with the DTECH FT232RL cable and the FX2 analyzer on
        the same motherboard USB connector, a capture started while the serial port was open stopped by itself
        within ~1.5 s, every time. Moving both to separate rear ports fixed it; this stays as a margin:
        release() before starting sigrok-cli, reclaim() once data flows."""
        self.s.close()

    def reclaim(self):
        """Reopen after release(). The drive keeps the port unlocked until reset; unlock again anyway."""
        self.s.open()
        time.sleep(0.1)
        self.s.reset_input_buffer()
        return self.unlock()

    def xfer(self, out: bytes, nreply: int) -> bytes:
        self.s.write(out)
        self.s.flush()
        r = self.s.read(nreply)
        if self.log:
            print(f"  > {out.hex(' ')}   < {r.hex(' ') or '(nothing)'}", file=sys.stderr)
        return r

    def command(self, cmd: int, args: bytes, nreply: int) -> bytes:
        """A command with arguments is acknowledged with 00 right after the command byte (firmware
        bank 1 $1DFB) and then collects its arguments, so command and arguments go in one write and the
        reply is the ack followed by the command's own reply."""
        if args:
            r = self.xfer(bytes([cmd]) + args, 1 + nreply)
            if r[:1] != b"\x00":
                return r
            return r[1:]
        return self.xfer(bytes([cmd]), nreply)

    SERIAL_ERR = (0x80, 0x84, 0x86, 0x8F)

    def recover(self):
        """After a serial error (overrun/framing/noise) the firmware ignores input until it sees a framing
        error with data 0 - a BREAK (bank 1 $1E4D) - then answers 84 and is ready again."""
        time.sleep(0.05)
        self.s.reset_input_buffer()
        self.s.send_break(0.01)
        time.sleep(0.05)
        r = self.s.read(4)
        self.s.reset_input_buffer()
        if self.log:
            print(f"  ! break sent, drive answered {r.hex(' ') or '(nothing)'}", file=sys.stderr)
        return r

    def unlock(self):
        return self.command(0x8E, KEY, 1)

    @property
    def prof(self):
        """Address profile of the drive's firmware (read once from the image header; port must be unlocked)."""
        if self._prof is None:
            self.rev, self._prof = drive_profiles.detect(self)
        return self._prof

    def unsafe(self):
        """Registers and the ASIC: reads there have side effects. Before the revision is known, every
        profile's ASIC range counts."""
        try:
            return [REGS, self.prof["asic"]]
        except (IOError, KeyError):
            return [REGS] + [pr["asic"] for pr in drive_profiles.PROFILES.values()]

    def call(self, addr, bank, a=0, b=0, x=0, y=0, timeout=10.0):
        """$D7: JSR addr in `bank` with registers set; runs in the main loop (deferred). Returns the reply
        after the ack: 00, 8 register bytes, 1 byte."""
        args = bytes([addr & 0xFF, addr >> 8, bank, y & 0xFF, y >> 8, x & 0xFF, x >> 8, a & 0xFF, b & 0xFF, 0, 0])
        old = self.s.timeout
        self.s.timeout = timeout
        try:
            return self.command(0xD7, args, 10)
        finally:
            self.s.timeout = old

    def peek16(self, addr):
        return (self.peek(addr) << 8) | self.peek(addr + 1)

    def peek(self, addr, bank=None, retries=5):
        for attempt in range(retries + 1):
            if bank is None:
                r = self.command(0xC1, bytes([addr & 0xFF, addr >> 8]), 2)
            else:
                r = self.command(0xD4, bytes([addr & 0xFF, addr >> 8, bank]), 2)
            if len(r) == 2 and r[0] == 0:
                return r[1]
            if attempt < retries and (not r or r[0] in self.SERIAL_ERR or r[0] == 0x94 or len(r) != 2):
                self.recovered += 1
                self.recover()
                time.sleep(0.1 * (attempt + 1))
                continue
            break
        if len(r) != 2 or r[0] != 0:
            code = r[0] if r else None
            raise IOError(f"peek ${addr:04X}: reply {r.hex(' ') or 'none'} "
                          f"({STATUS.get(code, 'no reply - check wiring, polarity, baud') if code is not None else 'no reply - check wiring, polarity, baud'})")
        return r[1]


def s16(v):
    return v - 0x10000 if v & 0x8000 else v


def head_status(p, quiet=False):
    a = p.prof
    off, last, unit = s16(p.peek16(a["head_offset"])), p.peek(a["last_track"]), p.peek(a["offset_unit"])
    step, target, track = p.peek16(a["stepper"]), p.peek16(a["stepper_target"]), p.peek(a["track"])
    flags = {k: p.peek(a["flags_" + k]) for k in ("adj", "remap", "head")}
    tab = p.peek16(a["track_table"] + 2 * track)
    adj = 0
    if a["seek_adjust"] and flags["head"] & 0x04 and not flags["adj"] & 0x03:
        adj = a["seek_adjust"] * (1 if track % 2 == 0 else -1)
    want = (tab + off + adj) & 0xFFFF
    want = (want >> 4) + ((want >> 3) & 1)
    st = {"offset_16ths": off, "offset_units": (off / unit if unit else None), "unit_16ths": unit, "last_track": last,
          "track": track, "table": tab, "adjust_16ths": adj, "stepper": step, "target": target, "expected": want, "flags": flags}
    if not quiet:
        print(f"track {track} (last track index {last}), stepper at {step} (target {target})")
        print(f"head offset = {off} sixteenths = {off / 16:+.2f} steps"
              + (f" = {off / unit:+.1f} units" if unit else "") + f"; one unit = {unit}/16 = {unit / 16:.2f} steps")
        print(f"table[{track}] = {tab} -> track centre at step {round(tab / 16)}; "
              + (f"read-path adjustment {adj:+d}/16; " if adj else "") + f"with the offset: step {want}")
        nb = [p.peek16(a["track_table"] + 2 * t) for t in range(min(last + 1, 30))]
        print("track centres (steps): " + " ".join(f"{t}:{v / 16:.0f}" for t, v in enumerate(nb)))
        print("flags " + " ".join(f"{k} ${a['flags_' + k]:04X}={v:02X}" for k, v in flags.items()))
    return st


def odd_flags(f, prof):
    """Flag bits that change the seek path in a way head_status does not model (07:08 $7ACF/$7B5A: adj b0/b3
    table adjustment, head b1 write-head offset, remap b7 track remap; 09:38 $80CE/$8393 also adj b1 and head
    b0). adj b2 (04) is set once a cartridge is identified and is not tested there."""
    m = prof["odd_masks"]
    return {k: f[k] for k in ("adj", "head", "remap") if f[k] & m[k]}


def head(p, a):
    sub = a.args[0] if a.args else "status"
    if sub == "status":
        head_status(p)
        return
    if not a.yes:
        sys.exit("this moves the head stepper (tape must be stopped): add --yes")
    before = head_status(p, quiet=True)
    odd = odd_flags(before["flags"], p.prof)
    if odd:
        sys.exit(f"drive flags change the seek path ({odd}) - not moving the head; send this output")
    if sub == "offset":
        n = int(a.args[1])
        # QIC-120 here: 1 unit = $3714/16 = 2.4 steps, tracks ~40 steps apart; the firmware's own retries use
        # +/-4 units (~a quarter of the way to the next track). Larger offsets could read the neighbour track.
        lim = 9 if a.wide else 4
        if not -lim <= n <= lim:
            sys.exit(f"offset must be -{lim}..{lim} units" + ("" if a.wide else
                     " (the firmware's own retry range for this format; --wide allows +/-9 on a tape with no data "
                     "on the neighbouring tracks)"))
        r1 = p.call(p.prof["set_offset"], 1, a=n & 0xFF)       # head offset = n * unit
        r2 = p.call(p.prof["seek"], 1, a=before["track"])      # re-seek the current track with the offset applied
        print(f"set offset reply {r1.hex(' ') or '(nothing)'}; seek reply {r2.hex(' ') or '(nothing)'}")
    elif sub == "seek":
        t = int(a.args[1])
        if not 0 <= t <= before["last_track"]:
            sys.exit(f"track must be 0..{before['last_track']}")
        r2 = p.call(p.prof["seek"], 1, a=t)
        print(f"seek reply {r2.hex(' ') or '(nothing)'}")
    else:
        sys.exit("head status | head offset N --yes | head seek TRACK --yes")
    after = head_status(p)
    moved = after["stepper"] - before["stepper"]
    print(f"stepper moved {moved:+d} steps ({before['stepper']} -> {after['stepper']}); expected {after['expected']}: "
          + ("OK" if after["stepper"] == after["expected"] else "MISMATCH - stop here and send this output"))


def check_addr(p, a, force):
    if force:
        return
    for lo, hi in p.unsafe():
        if lo <= a <= hi and not force:
            sys.exit(f"${a:04X} is in ${lo:04X}-${hi:04X} (registers / ASIC): reading may disturb the drive; --force to override")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dev")
    ap.add_argument("cmd", choices=["unlock", "lock", "peek", "dump", "verify", "motion", "speed", "head"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--baud", type=int, default=19200)
    ap.add_argument("--bank", type=int, choices=[0, 1])
    ap.add_argument("--timeout", type=float, default=0.5)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true", help="show every byte sent/received")
    ap.add_argument("--yes", action="store_true", help="confirm a command that moves the tape")
    ap.add_argument("--wide", action="store_true",
                    help="head offset: allow up to +/-9 units (about half a track: only on a tape whose "
                         "neighbouring tracks hold no data, e.g. the track-0-only scratch tape)")
    a = ap.parse_args()
    p = Port(a.dev, a.baud, a.timeout, a.verbose)

    if a.cmd == "unlock":
        r = p.unlock()
        if r == b"\x00":
            print("unlocked (reply 00)")
        else:
            print(f"reply {r.hex(' ') or '(nothing)'}: {STATUS.get(r[0], '?') if r else 'no reply - check wiring, polarity (lines may be inverted), baud'}")
            print("note: if the port was already unlocked, $8E is taken as the unlock command again and the reply is still 00")
        return
    if a.cmd == "lock":
        print("reply", p.xfer(b"\x8F", 1).hex() or "(nothing)")
        return
    if a.cmd == "peek":
        addr = int(a.args[0], 16)
        n = int(a.args[1]) if len(a.args) > 1 else 1
        out = []
        for i in range(n):
            check_addr(p, addr + i, a.force)
            out.append(p.peek(addr + i, a.bank))
        print(f"${addr:04X}: " + " ".join(f"{b:02X}" for b in out))
        return
    if a.cmd == "dump":
        addr, n, path = int(a.args[0], 16), int(a.args[1], 16), a.args[2]
        buf = bytearray()
        t0 = time.time()
        for i in range(n):
            check_addr(p, addr + i, a.force)
            buf.append(p.peek(addr + i, a.bank))
            if i % 256 == 255:
                print(f"\r{i + 1}/{n} bytes, {(i + 1) / (time.time() - t0):.0f} B/s", end="", file=sys.stderr)
        open(path, "wb").write(buf)
        print(f"\nwrote {len(buf)} bytes to {path}" + (f" ({p.recovered} serial errors recovered)" if p.recovered else ""))
        return
    if a.cmd == "head":
        head(p, a)
        return
    if a.cmd == "speed":
        # $2880 = speed index the next motor start uses (bank 1 $7444); $205E = this cartridge's read speed.
        # `speed` shows both; `speed fix --yes` writes $205E into $2880 (service poke $C0: lo, hi, data).
        sf, sn = p.prof["speed_fmt"], p.prof["speed_now"]
        fmt, cur = p.peek(sf), p.peek(sn)
        print(f"read speed for this cartridge (${sf:04X}) = {fmt}, next start will use (${sn:04X}) = {cur}")
        if a.args and a.args[0] == "fix":
            if cur == fmt:
                print("already equal - nothing to do"); return
            lo, hi = p.prof["speed_range"]
            if not (lo <= fmt <= hi):
                sys.exit(f"${sf:04X} = {fmt} is not a valid speed index ({lo}..{hi}) - not writing")
            if not a.yes:
                sys.exit(f"this writes drive RAM (${sn:04X}): add --yes")
            r = p.command(0xC0, bytes([sn & 0xFF, sn >> 8, fmt]), 1)
            now = p.peek(sn)
            print(f"poke reply {r.hex() or '(nothing)'}; ${sn:04X} now {now}")
        return
    if a.cmd == "motion" and a.args and a.args[0] == "run":
        # motion run DIRECTION SECONDS GOFILE: open the port now, release it while waiting for GOFILE
        # (the analyzer starts meanwhile), reopen, then move the tape for SECONDS and stop. Started before a
        # capture so no process starts while the analyzer streams. Always stops on exit, SIGTERM or Ctrl-C.
        import signal
        direction, secs, gofile = a.args[1], float(a.args[2]), a.args[3]
        if not a.yes:
            sys.exit("this moves the tape: add --yes")
        code = {"forward": 0x40, "reverse": 0x41}[direction]
        moving = [False]

        def stop(signum=None, _frame=None):
            if moving[0]:
                p.s.timeout = 15
                r = p.xfer(b"\x42", 1)
                why = "timer" if signum is None else "signal"
                print(f"stop ({why}): reply {r.hex() or '(nothing)'}", flush=True)
                moving[0] = False
            sys.exit(0)
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        p.release()                       # port closed while the analyzer starts (see Port.release)
        print(f"ready, waiting for {gofile}", flush=True)
        while not os.path.exists(gofile):
            time.sleep(0.05)
        r = p.reclaim()
        if r[:1] != b"\x00":
            print(f"service port did not answer after reopening (reply {r.hex() or 'none'}) - not moving", flush=True)
            sys.exit(1)
        p.s.timeout = 15
        moving[0] = True
        r = p.xfer(bytes([code]), 1)
        print(f"{direction}: reply {r.hex() or '(nothing)'} {STATUS.get(r[0], '') if r else ''}", flush=True)
        if r != b"\x00":
            stop()
        t_end = time.time() + secs
        while time.time() < t_end:
            time.sleep(0.05)
        stop()
    if a.cmd == "motion":
        # group 2 motion commands (docs/SERVICE_PORT.md): zone-checked start forward/reverse, stop
        codes = {"forward": 0x40, "reverse": 0x41, "stop": 0x42}
        if not a.args or a.args[0] not in codes:
            sys.exit("motion forward|reverse|stop")
        if a.args[0] != "stop" and not a.yes:
            sys.exit("this moves the tape: use a write-protected scratch cartridge, keep the host idle, add --yes")
        p.s.timeout = 15          # deferred: replies once the tape is at speed / stopped
        r = p.xfer(bytes([codes[a.args[0]]]), 1)
        print(f"{a.args[0]}: reply {r.hex() or '(nothing)'} {STATUS.get(r[0], '') if r else ''}")
        return
    if a.cmd == "verify":
        if not a.args and not p.prof["image"]:
            sys.exit(f"no reference image for {p.prof['name']}: give one as an argument")
        img = open(a.args[0] if a.args else os.path.join(FWDIR, p.prof["image"]), "rb").read()
        # a few fixed flash locations in each bank: reset vector, dispatcher tables, unlock key
        spots = [(0, 0xFFFE, 2), (1, 0xFFFE, 2), (0, 0x4000, 32), (1, 0x4000, 32)]
        if p.rev == "=07:08":
            spots += [(1, 0x1F05, 24), (1, 0x5D7F, 8), (0, 0x410C, 8)]
        bad = 0
        for bank, addr, n in spots:
            got = bytes(p.peek(addr + i, bank) for i in range(n))
            want = img[bank * 0x10000 + addr: bank * 0x10000 + addr + n]
            ok = got == want
            bad += not ok
            print(f"bank {bank} ${addr:04X}: {got.hex(' ')}  {'OK' if ok else 'DIFFERS from image ' + want.hex(' ')}")
        print("all match the firmware image" if not bad else f"{bad} mismatches")


if __name__ == "__main__":
    try:
        main()
    except IOError as e:
        sys.exit(f"error: {e}")
