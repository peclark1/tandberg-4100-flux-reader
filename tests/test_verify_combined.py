"""2027-01-01, 1989 SAVSYS vol 2: blocks 22,822 and 132,101 were shown "recovered, reads combined" by the app
(their failed reads broke in different places) and the export, which runs the actual CRC search, left both bad.
On the real drive a combined block now counts as recovered only when the same CRC search finds it."""
import tempfile

import numpy as np

from qicflux import formats as F
from qicflux.crc import crc16_qic
from qicrecover.engine import BAD, RECOVERED, Engine, Settings
from qicrecover.sim import SimDrive

FMT = F.QIC120


def engine():
    d = SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0)
    e = Engine(d, tempfile.mkdtemp(), settings=Settings(min_rest_s=2, reverse_rest_s=3))
    e.setup(True)
    e._verify_cap = True                 # behave like the real drive
    return e


def good_block(addr, track, seed=3):
    rng = np.random.default_rng(seed)
    data = rng.integers(0, 256, FMT.data_len, dtype=np.uint8).tobytes()
    msg = data + bytes([track, (addr >> 16) & 0x0F, (addr >> 8) & 0xFF, addr & 0xFF])
    return msg + crc16_qic(msg, 0).to_bytes(2, "big")


def copy(good, changes, flagged, pid, addr):
    p = bytearray(good)
    for j, v in changes.items():
        p[j] = v
    m = bytearray(len(good))
    for j in flagged:
        m[j] = 1
    return {"pass": pid, "tape_addr": addr, "payload": bytes(p), "mask": bytes(m), "alt": [], "crc_kx": (0, 0),
            "source": "flux"}


def feed(e, track, addr, copies):
    for c in copies:
        e.copies.setdefault((track, addr), []).append(c)
        e._merge(track, addr, False, [j for j, v in enumerate(c["mask"]) if v], "flux")
    return e.blocks[(track, addr)]


def test_combined_reads_that_pass_the_crc_count_as_recovered():
    e = engine()
    track, addr = 1, 700
    tape = 17_339 + addr
    g = good_block(tape, track)
    b = feed(e, track, addr, [copy(g, {10: g[10] ^ 0x5A}, [10], 1, tape),
                              copy(g, {200: g[200] ^ 0x11}, [200], 2, tape)])
    assert b["state"] == RECOVERED and b["src"] == "multipass" and "offline repair" in b["verify"]


def test_combined_reads_that_do_not_pass_stay_bad():
    e = engine()
    track, addr = 7, 900
    tape = 121_144 + addr
    g = good_block(tape, track, seed=5)
    # each read flags a different byte (the old shortcut said "recovered"), but both also carry unflagged junk
    # in the same places, so no combination of what was read passes the CRC
    junk = {300 + k: (g[300 + k] ^ 0x77) for k in range(6)}
    b = feed(e, track, addr, [copy(g, {**junk, 10: g[10] ^ 1}, [10], 1, tape),
                              copy(g, {**junk, 20: g[20] ^ 1}, [20], 2, tape)])
    assert b["state"] == BAD and b["src"] == "unverified"
    info = e.block_info(track, addr)
    assert info["state"] == "bad" and info["src"] == "unverified"


def test_old_reads_without_bytes_are_not_trusted_on_the_real_drive():
    e = engine()
    track, addr = 2, 50
    e._merge(track, addr, False, [1, 2], "flux")
    e._merge(track, addr, False, [3, 4], "flux")
    assert e.blocks[(track, addr)]["state"] == BAD


def test_simulator_keeps_the_shortcut():
    e = engine()
    e._verify_cap = False
    e._merge(3, 60, False, [1, 2], "flux")
    e._merge(3, 60, False, [3, 4], "flux")
    assert e.blocks[(3, 60)]["state"] == RECOVERED


def test_stored_reads_are_checked_again_when_the_project_reopens():
    import json

    class Real(SimDrive):
        def capabilities(self):
            return dict(super().capabilities(), verify_combined=True)

    d = Real(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0)
    e = Engine(d, tempfile.mkdtemp(), settings=Settings(min_rest_s=2, reverse_rest_s=3))
    e.setup(True)
    track, addr = 1, 700
    tape = 17_339 + addr
    g = good_block(tape, track)
    cs = [copy(g, {10: g[10] ^ 0x5A}, [10], 1, tape), copy(g, {200: g[200] ^ 0x11}, [200], 2, tape)]
    for c in cs:
        e.db.execute("insert into readings(pass_id, track, addr, pos, ok, bad, source) values(?,?,?,?,?,?,?)",
                     (c["pass"], track, addr, 0.0, 0, json.dumps([j for j, v in enumerate(c["mask"]) if v]), "flux"))
        e.db.execute("insert into copies(pass_id, track, addr, tape_addr, payload, mask, alt, crc_k, crc_x, source) "
                     "values(?,?,?,?,?,?,?,?,?,?)", (c["pass"], track, addr, tape, c["payload"], c["mask"], "[]", 0, 0,
                                                     "flux"))
    e.db.commit()
    e._save()
    e2 = Engine(Real(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0), e.dir,
                settings=Settings(min_rest_s=2, reverse_rest_s=3))
    assert e2.blocks[(track, addr)]["state"] == RECOVERED and e2.blocks[(track, addr)].get("verify")
