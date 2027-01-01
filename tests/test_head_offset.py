"""Head offset: the alignment edge logic on the real 2026-12-14 sweep, offset choices, and RealDrive's
service-port head moves against a fake port."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

from qicrecover.drive import offset_choices, offset_label
from qicrecover.engine import Engine, Settings

# ~/snap/sweep2, track 0 of the QIC-120 scratch tape (offset: median, p10, scored, bad)
SWEEP2 = {-9: (30.4, 28.2, 1311, 64), -8: (31.5, 29.3, 1326, 9), -6: (33.6, 30.3, 1326, 8),
          -4: (31.2, 29.2, 1326, 8), 0: (31.8, 29.6, 1325, 8), 4: (32.8, 29.8, 1324, 9),
          6: (34.9, 31.9, 1323, 12), 8: (32.5, 29.9, 1321, 12), 9: (29.6, 17.5, 1206, 100)}


class _E:
    s = Settings()
    _best_offset = Engine._best_offset


def pts(d):
    return {o: {"median": m, "p10": p, "n": n, "bad": b} for o, (m, p, n, b) in d.items()}


def test_real_sweep_centre_is_zero_with_both_edges():
    best, plateau, edges = _E()._best_offset(pts(SWEEP2))
    assert best == 0 and plateau == [-8, -6, -4, 0, 4, 6, 8] and edges == {"low": True, "high": True}


def test_capped_sweep_reports_no_edges():
    best, plateau, edges = _E()._best_offset(pts({o: v for o, v in SWEEP2.items() if abs(o) <= 4}))
    assert best == 0 and edges == {"low": False, "high": False}


def test_shifted_track_moves_best():
    # a tape written ~5 units off: the - side falls off inside the window
    d = {-4: (25.0, 15.0, 1100, 150), -2: (30.0, 28.0, 1300, 30), 0: (32.0, 29.5, 1320, 9),
         2: (32.0, 29.8, 1321, 8), 4: (31.5, 29.4, 1322, 9)}
    best, plateau, edges = _E()._best_offset(pts(d))
    assert plateau == [0, 2, 4] and best == 2 and edges == {"low": True, "high": False}


def test_offset_choices():
    assert offset_choices({"head_offset_steps": 2}) == [-2, -1, 0, 1, 2]
    real = {"head_offset_steps": 4, "head_offset_step": 2, "head_offset_unit": "unit",
            "head_offset_unit_steps": 2.375}
    assert offset_choices(real) == [-4, -2, 0, 2, 4]
    assert offset_choices({}) == [0]
    assert offset_label(4, real) == "+4 units (≈+9.5 steps)"
    assert offset_label(-1, {}) == "-1 step"


def _prof(rev="=07:08"):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    import drive_profiles
    return drive_profiles.PROFILES[rev]


class FakePort:
    """Just enough of the firmware: head offset, unit, table, stepper/target, current track - at the addresses
    of the given firmware profile (07:08 TDC 4100 by default)."""

    def __init__(self, rev="=07:08"):
        self.prof = a = _prof(rev)
        self.mem = {a["last_track"]: 14, a["offset_unit"]: 38, a["track"]: 0, a["flags_adj"]: 4,
                    a["flags_remap"]: 4, a["flags_head"]: 4}
        self.off, self.step = 0, 1733
        self.table0 = 27728
        self.tables = {}                  # track -> table entry (else table0)
        self.calls = []

    def peek(self, addr):
        a = self.prof
        w = {a["head_offset"]: self.off & 0xFFFF, a["stepper"]: self.step, a["stepper_target"]: self.step,
             a["track_table"]: self.table0}
        for t in range(30):
            w[a["track_table"] + 2 * t] = self.tables.get(t, self.table0)
        for base, v in w.items():
            if addr in (base, base + 1):
                return (v >> 8) if addr == base else (v & 0xFF)
        return self.mem.get(addr, 0)

    def peek16(self, a):
        return (self.peek(a) << 8) | self.peek(a + 1)

    def call(self, addr, bank, a=0, **k):
        self.calls.append((addr, a))
        if addr == self.prof["set_offset"]:
            self.off = (a - 256 if a & 0x80 else a) * self.mem[self.prof["offset_unit"]]
        elif addr == self.prof["seek"]:
            pr = self.prof
            adj = 0
            if pr["seek_adjust"] and self.mem[pr["flags_head"]] & 4 and not self.mem[pr["flags_adj"]] & 3:
                adj = pr["seek_adjust"] * (1 if a % 2 == 0 else -1)
            w = (self.tables.get(a, self.table0) + self.off + adj) & 0xFFFF
            self.step = (w >> 4) + ((w >> 3) & 1)
            self.mem[pr["track"]] = a
        return b"\x00" * 10


def real(port):
    from qicrecover.real import RealDrive
    d = RealDrive()
    d.p = port
    d.a = port.prof
    return d


def test_real_drive_offset_moves_and_returns():
    p = FakePort()
    d = real(p)
    caps = d.capabilities()
    assert offset_choices(caps) == [-4, -2, 0, 2, 4] and caps["head_offset_unit_steps"] == 2.375
    d.seek_track(0, 4)
    assert p.step == 1743 and d.head_offset == 4
    d.seek_track(0, -4)
    assert p.step == 1724
    d.seek_track(0)
    assert p.step == 1733 and p.off == 0
    n = len(p.calls)
    d.seek_track(0)                       # already there: no calls
    assert len(p.calls) == n
    d.seek_track(1, 2)                    # other tracks: same routine, table entry of that track
    assert p.calls[-1] == (0x7ACF, 1)


def test_slr5_profile_uses_its_own_routines():
    """SLR5 09:38: same seek/offset code as 07:08, moved (bank 1 $80CE / $8058, offset at $35B5)."""
    p = FakePort("=09:38")
    d = real(p)
    p.table0, p.tables = 27977, {1: 27273}     # the scratch tape's QIC-120 table on the SLR5, 2026-12-28
    p.step = 2341
    d.seek_track(0, 4)
    assert p.calls == [(0x8058, 4), (0x80CE, 0)] and p.step == 1754      # seen on the drive
    d.seek_track(0, -4)
    assert p.step == 1735
    d.seek_track(0)
    assert p.step == 1744 and p.off == 0
    d.seek_track(1)
    assert p.step == 1709


def test_real_drive_refuses():
    import pytest
    from qicrecover.drive import DriveError
    p = FakePort()
    d = real(p)
    for bad in (lambda: d.seek_track(0, 6), lambda: d.seek_track(15)):
        with pytest.raises(DriveError):
            bad()
    d.direction = "forward"
    with pytest.raises(DriveError):
        d.seek_track(0, 2)
    d.direction = None
    p.mem[p.prof["flags_head"]] = 0x06    # write-head offset flag set: seek path differs
    with pytest.raises(DriveError):
        d.seek_track(0, 2)
    assert p.calls == []


class MotionPort(FakePort):
    """Counter runs at 670 counts/s after a start command and halts after `run_s` (the drive's EOT stop)."""

    class S:
        timeout = 1

    def __init__(self, run_s):
        super().__init__()
        import time
        self.s, self.t0, self.run_s, self.raw0, self.sign = self.S(), None, run_s, 5000, 0
        self.now = time.time

    def counter(self):
        if self.t0 is None:
            return self.raw0
        return int(self.raw0 + self.sign * 670 * min(self.now() - self.t0, self.run_s))

    def xfer(self, out, n):
        if out[0] in (0x40, 0x41):
            self.raw0, self.t0, self.sign = self.counter(), self.now(), 1 if out[0] == 0x40 else -1
        elif out[0] == 0x42:
            self.raw0, self.t0 = self.counter(), None
        return b"\x00"

    def peek(self, a):
        pos = self.prof["pos"]
        if pos <= a < pos + 4:
            return (self.counter() >> (8 * (3 - (a - pos)))) & 0xFF
        return super().peek(a)


def test_drive_stop_at_eot_ends_the_pass(tmp_path):
    import time
    from qicrecover import real as R
    p = MotionPort(run_s=2.5)
    d = real(p)
    cap = str(tmp_path / "c.bin")
    open(cap, "wb").close()
    d.cal = {"bot": 5000 - R.BOT_POS}
    d.sig = object()                      # "capture running" for the sample recorder
    d.capture_path = d.cap_path = cap
    d.move("forward")
    t0 = time.time()
    while d.moving():                     # the engine's loop: moving(), sleep, position(), ...
        with open(cap, "ab") as f:        # the analyzer writing samples
            f.write(b"\0" * 1600)
        time.sleep(0.25)
        d.position()
        assert time.time() - t0 < 8
    took = time.time() - t0
    assert d.ended == "drive stopped at EOT" and d.at_end
    assert 3.4 < took < 4.5, took           # ran the whole 2.5 s, then 1 s of standing still
    assert abs(d.position() - (R.BOT_POS + 670 * 2.5)) < 30
    smp = d.capture_samples[cap]
    assert len(smp) > 10 and smp[-1][1] > smp[0][1]


def test_block_counters_interpolate_and_mirror(tmp_path):
    from types import SimpleNamespace as NS
    d = real(FakePort())
    cap = str(tmp_path / "c.bin")
    with open(cap, "wb") as f:
        f.write(b"\0" * 1000)
    d.capture_samples[cap] = [(0, 100), (500, 150), (750, 175), (1000, 200)]
    blocks = [NS(start_tick=250, addr=1), NS(start_tick=750, addr=2)]
    assert list(d._block_counters(cap, blocks, rev=False)) == [125, 175]
    assert list(d._block_counters(cap, blocks, rev=True)) == [175, 125]


def test_start_into_the_end_is_a_zero_length_motion():
    p = MotionPort(run_s=1)
    d = real(p)
    d.end_side = "EOT"
    d.move("forward")
    assert d.moving() is None and d.ended == "already at EOT"
    assert p.t0 is None                   # no motion command was sent
    d.move("reverse")
    assert d.moving() == "reverse" and d.end_side is None
    d.stop()


def test_torn_counter_read_is_rejected():
    d = real(FakePort())
    POS_ADDR = d.a["pos"]
    seq = iter([2678, 2561, 2683])        # the middle read tore (2026-12-14 counter_watch line 26)
    d._peek32_once = lambda a: next(seq)
    assert d._peek32(POS_ADDR) == 2678
    seq2 = iter([2800, 2810])
    d._peek32_once = lambda a: next(seq2)
    assert d._peek32(POS_ADDR) == 2810


def test_serial_port_is_closed_while_the_analyzer_starts(tmp_path):
    """2026-12-27: with the DTECH port open, a capture started at that moment died within ~1.5 s."""
    import pytest
    from qicrecover import real as R
    from qicrecover.drive import DriveError
    events = []

    class P(FakePort):
        def release(self):
            events.append("release")

        def reclaim(self):
            events.append("reclaim")
            return b"\x00"

    class Proc:
        def __init__(self, rc=None):
            self.rc = rc

        def poll(self):
            return self.rc

    d = real(P())
    d.rate = "1m"
    cap = str(tmp_path / "c.bin")

    def launch(path, log):
        events.append("launch")
        with open(path, "wb") as f:
            f.write(b"\0" * int(R.SETTLE_S * 1e6))
        d.sig = Proc()
    d._launch_sigrok = launch
    d.stop_capture = lambda: events.append("stop")
    d.start_capture(cap)
    assert events == ["release", "launch", "reclaim"]

    events.clear()                                   # the analyzer dies during the settle time
    def launch_dies(path, log):
        events.append("launch")
        open(path, "wb").close()
        d.sig = Proc(rc=0)
    d._launch_sigrok = launch_dies
    with pytest.raises(DriveError, match="did not start streaming"):
        d.start_capture(cap)
    assert events[0] == "release" and events[-1] == "reclaim"   # port back in any case (to stop the tape)


def test_blocks_outside_the_at_speed_readings_get_no_counter(tmp_path):
    """2026-12-27: interpolating across the stop (no readings while the drive halts) put the last ~25 blocks of
    every re-read pass up to 50 counts off - a false tape-slip stop."""
    import math
    from types import SimpleNamespace as NS
    d = real(FakePort())
    cap = str(tmp_path / "c.bin")
    with open(cap, "wb") as f:
        f.write(b"\0" * 2000)
    # at speed from sample 100 to 1000 (counter 0 -> 900), then stopped; one reading after the halt
    d.capture_samples[cap] = [(100, 0, True), (400, 300, True), (700, 600, True), (1000, 900, True),
                              (1900, 960, False)]
    blocks = [NS(start_tick=t, addr=i) for i, t in enumerate((50, 500, 1000, 1400))]
    out = d._block_counters(cap, blocks, rev=False)
    assert math.isnan(out[0])                    # before the first at-speed reading
    assert out[1] == 400 and out[2] == 900       # inside: interpolated
    assert math.isnan(out[3])                    # read while the tape was stopping: not 940-ish


def test_stop_takes_a_last_at_speed_sample(tmp_path):
    p = MotionPort(run_s=10)
    d = real(p)
    cap = str(tmp_path / "c.bin")
    open(cap, "wb").close()
    d.sig = object()
    d.capture_path = d.cap_path = cap
    d.move("forward")
    import time
    time.sleep(0.2)
    with open(cap, "ab") as f:
        f.write(b"\0" * 5000)
    d.stop()
    smp = d.capture_samples[cap]
    assert smp[-1][2] is True and smp[-1][0] == 5000      # taken just before the stop command, while moving


class RetryDrive:
    """Fake sg_raw: MODE SENSE / MODE SELECT on page 01h."""

    def __init__(self, retries=24, accept=True, wp=True):
        self.retries, self.accept, self.calls, self.wp = retries, accept, [], wp

    def sg(self, *args):
        from types import SimpleNamespace as NS
        assert "{dev}" in args
        self.calls.append(args[-6])
        if args[-6] == "00":                                    # TEST UNIT READY
            return NS(returncode=0, stderr="")
        if args[-6] == "1a":                                    # MODE SENSE(6)
            out = args[args.index("-o") + 1]
            with open(out, "wb") as f:
                # as the real drive answered on 2026-12-27: header 17 06 92 08, an 8-byte block descriptor,
                # then page 01h with the PS bit (81 0a 28 NN ...)
                f.write(bytes([0x17, 0x06, 0x92 if self.wp else 0x12, 0x08, 0, 0, 0, 0, 0, 0, 0x02, 0,
                               0x81, 0x0A, 0x28, self.retries, 0, 0, 0, 0, 0x10, 0, 0, 0]))
            return NS(returncode=0, stderr="")
        data = open(args[args.index("-i") + 1], "rb").read()    # MODE SELECT(6)
        if self.accept:
            self.retries = data[7]
            return NS(returncode=0, stderr="")
        return NS(returncode=1, stderr="sg_raw: Permission denied")


def test_prime_sets_read_retries_to_one_first():
    import pytest
    from qicrecover.drive import DriveError
    d = real(FakePort())
    fake = RetryDrive(retries=24)
    d._sg = fake.sg
    assert "read retries: 1" in d.ensure_one_retry()
    assert fake.retries == 1 and fake.calls == ["1a", "15", "1a"]

    d2 = real(FakePort())
    fake2 = RetryDrive(retries=24, accept=False)
    d2._sg = fake2.sg
    ran = []
    d2._sudo = lambda *cmd: ran.append(cmd)
    with pytest.raises(DriveError, match="could not set the drive's read retries"):
        d2.prime()
    assert ran == []                                            # no rewind, no read: the tape never moved

    d3 = real(FakePort())
    fake3 = RetryDrive(retries=1)
    d3._sg = fake3.sg
    d3.ensure_one_retry()
    assert fake3.calls == ["1a"]                                # already 1: nothing written


def test_sg_falls_back_to_the_generic_device(monkeypatch):
    """2026-12-27: SG_IO through /dev/nst0 is refused for non-root; the drive's /dev/sgN may work."""
    import subprocess
    from types import SimpleNamespace as NS
    d = real(FakePort())
    d._sg_devices = lambda: ["/dev/nst0", "/dev/sg1"]
    tried = []

    def run(cmd, **kw):
        tried.append(cmd)
        ok = cmd[0] == "sg_raw" and "/dev/sg1" in cmd
        return NS(returncode=0 if ok else 99, stderr="" if ok else "do_scsi_pt: Operation not permitted")
    monkeypatch.setattr(subprocess, "run", run)
    r = d._sg("-r", "32", "{dev}", "1a", "00", "01", "00", "20", "00")
    assert r.returncode == 0 and d.sg_route == "/dev/sg1"
    assert [c[0] for c in tried] == ["sg_raw", "sg_raw"]             # no sudo needed


def test_prime_refuses_a_cartridge_that_is_not_write_protected():
    import pytest
    from qicrecover.drive import DriveError
    d = real(FakePort())
    fake = RetryDrive(retries=1, wp=False)
    d._sg = fake.sg
    ran = []
    d._sudo = lambda *cmd: ran.append(cmd)
    with pytest.raises(DriveError, match="NOT write-protected"):
        d.prime()
    assert ran == []                                            # tape never moved
    assert d.read_retries() == 1 and d.write_protected is False


def test_prime_sets_the_start_speed_when_the_drive_read_fails():
    """2026-12-27: QIC-120 at speed index 6; the one-block read failed (EIO) and $2880 stayed 5."""
    from types import SimpleNamespace as NS
    SPEED_FMT, SPEED_NOW = _prof()["speed_fmt"], _prof()["speed_now"]

    class P(FakePort):
        def command(self, cmd, args, n):
            assert cmd == 0xC0 and args[:2] == bytes([0x80, 0x28])     # poke $2880 only
            self.mem[SPEED_NOW] = args[2]
            return b"\x00"
    p = P()
    p.mem[SPEED_FMT], p.mem[SPEED_NOW] = 6, 5
    d = real(p)
    d._sg = RetryDrive(retries=1).sg
    d._sudo = lambda *cmd: NS(returncode=1 if cmd[0] == "dd" else 0, stderr="dd: IO error: Input/output error")
    note = d.prime()
    assert p.mem[SPEED_NOW] == 6
    assert "prime read failed" in note and "start speed was set to this cartridge's 6" in note


def test_motion_commands_restore_the_port_timeout():
    """A peek after a motion command must use the normal timeout, not the 15 s the motion reply may take."""
    p = MotionPort(run_s=1)
    p.s.timeout = 0.5
    d = real(p)
    d.move("forward")
    assert p.s.timeout == 0.5
    d.stop()
    assert p.s.timeout == 0.5


def test_slr5_prime_keeps_the_drives_own_read_speed():
    """SLR5: $2060 said 14 but the drive read (and the reverse track only decodes) at 12 - no poke."""
    from types import SimpleNamespace as NS

    class P(FakePort):
        def command(self, cmd, args, n):
            raise AssertionError("no speed poke on the SLR5")
    p = P("=09:38")
    p.mem[p.prof["speed_fmt"]], p.mem[p.prof["speed_now"]] = 14, 12
    d = real(p)
    d._sg = RetryDrive(retries=1).sg
    d._sudo = lambda *cmd: NS(returncode=1 if cmd[0] == "dd" else 0, stderr="dd: IO error: Input/output error")
    note = d.prime()
    assert p.mem[p.prof["speed_now"]] == 12 and "read speed 12, as the drive chose it" in note


def test_capture_goes_to_ram_first_and_moves_into_the_project(tmp_path, monkeypatch):
    """capture_tmp (e.g. /dev/shm): sigrok writes there; stop_capture moves the file to the project path."""
    from qicrecover import real as R
    monkeypatch.setattr(R, "MIN_FREE_TMP", 0)
    monkeypatch.setattr(R, "MIN_FREE", 0)

    class Proc:
        stdin = None

        def poll(self):
            return 0

    ram, proj = tmp_path / "shm", tmp_path / "proj"
    ram.mkdir()
    proj.mkdir()
    d = real(FakePort())
    d.p = None
    d.rate, d.capture_tmp = "1m", str(ram)
    cap = str(proj / "pass0001.cap")
    written = []

    def launch(path, log):
        written.append(path)
        with open(path, "wb") as f:
            f.write(b"\1" * int(R.SETTLE_S * 1e6))
        d.sig = Proc()
    d._launch_sigrok = launch
    d.start_capture(cap)
    assert written == [str(ram / "pass0001.cap")] and not os.path.exists(cap)
    d._last = (0.0, None)
    d._peek32 = lambda a: 5
    d._raw()
    assert d.samples and d.samples[-1][0] == int(R.SETTLE_S * 1e6)    # size read from the RAM copy
    assert d.stop_capture() == cap
    assert os.path.getsize(cap) == int(R.SETTLE_S * 1e6) and not os.path.exists(written[0])
    assert open(cap + ".rate").read().strip() == "1000000"


def test_prime_asks_again_when_the_first_answer_says_not_write_protected():
    """2026-12-29 / 2027-01-01: Setup failed once with a SAFE cartridge, then worked unchanged."""
    d = real(FakePort())
    fake = RetryDrive(retries=1, wp=False)
    senses = []

    def sg(*args):
        if args[-6] == "1a":
            senses.append(1)
            fake.wp = len(senses) > 1                  # the first answer is stale
        return fake.sg(*args)
    d._sg = sg
    ran = []
    d._sudo = lambda *cmd: (ran.append(cmd), __import__("types").SimpleNamespace(returncode=0, stderr="",
                                                                                 stdout=""))[1]
    try:
        d.prime()
    except Exception as e:                              # noqa: BLE001 - later steps need a real drive
        assert "NOT write-protected" not in str(e)
    assert d.write_protected is True and len(senses) >= 2
