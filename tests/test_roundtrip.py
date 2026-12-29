"""End-to-end tests: synthetic files -> QIC track bits -> noisy flux -> capture file -> qicflux -> .tap.

Run:  python -m tests.test_roundtrip   (from the kit root)
"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from qicflux import formats as F, synth as S                      # noqa: E402
from qicflux.cli import main as cli                                 # noqa: E402
from qicflux.simh import read_tap                                   # noqa: E402

RNG = np.random.default_rng(1234)
TMP = tempfile.mkdtemp(prefix="qicflux_")


def payload(n, seed):
    return np.random.default_rng(seed).integers(0, 256, n, dtype=np.uint8).tobytes()


def expect_records(tap, expected):
    got = read_tap(tap)
    got = [(k, d) for k, d, bad in got if k != "eom"]
    assert len(got) == len(expected), f"item count {len(got)} != {len(expected)}"
    for i, ((gk, gd), (ek, ed)) in enumerate(zip(got, expected)):
        assert gk == ek, f"item {i}: {gk} != {ek}"
        assert gd == ed, f"item {i}: data mismatch ({len(gd)} vs {len(ed)} bytes)"
    return got


def test_qic525_fixed_with_damage_and_ecc():
    # three "files" of fixed 512-byte records (multiples of 1024 per file)
    files = [payload(512 * 40, 1), payload(512 * 64, 2), payload(512 * 30, 3)]
    items = []
    for fd in files:
        items.append(("rec", fd))
        items.append(("fm", b""))
    phys = S.physical_525(items, variable=False)
    blocks = S.framed_525(phys)
    bits = S.bits_525(blocks)
    t = S.bits_to_flux(bits, F.QIC525.cell_s, RNG)
    # damage: two blocks in frame 2 (recoverable by ECC), and 3 blocks in frame 5 on capture A only
    blk_s = (F.QIC525.payload_bits + 467) * F.QIC525.cell_s
    t0 = 3000 * F.QIC525.cell_s
    tA = t
    for k in (2 * 16 + 3, 2 * 16 + 9, 3 * 16 + 1, 3 * 16 + 2, 3 * 16 + 4):
        tA = S.damage(tA, t0 + (k + 0.4) * blk_s, 0.15 * blk_s, RNG, mode="noise")
    capA = os.path.join(TMP, "q525_A.bin")
    S.write_sigrok(capA, tA, 24e6)
    out = os.path.join(TMP, "q525_A.tap")
    cli(["run", capA, "--format", "qic525", "--samplerate", "24e6", "-o", out, "-q"])
    got = read_tap(out)
    bad = [i for i, (k, d, b) in enumerate(got) if b]
    assert bad, "frame 3 has 3 bad blocks; expected flagged bad records with a single capture"
    # second capture of the same track with different damage -> merge fixes everything
    tB = t
    for k in (3 * 16 + 7, 4 * 16 + 2):
        tB = S.damage(tB, t0 + (k + 0.5) * blk_s, 0.1 * blk_s, RNG, mode="dropout")
    capB = os.path.join(TMP, "q525_B.qfx")
    S.write_qfx(capB, tB + 0.0123)
    out2 = os.path.join(TMP, "q525_AB.tap")
    cli(["run", capA, capB, "--format", "qic525", "--samplerate", "24e6", "-o", out2, "-q"])
    expected = []
    for fd in files:
        expected += [("record", fd[i:i + 512]) for i in range(0, len(fd), 512)]
        expected.append(("tapemark", b""))
    expect_records(out2, expected)
    print("QIC-525 fixed: OK (single capture flagged", len(bad), "bad records; merged capture byte-exact)")


def test_qic525_variable():
    recs = [payload(5000, 10), payload(1024, 11), payload(77, 12), payload(3000, 13), payload(2048, 14)]
    items = [("rec", r) for r in recs[:3]] + [("fm", b"")] + [("rec", r) for r in recs[3:]] + [("fm", b"")]
    blocks = S.framed_525(S.physical_525(items, variable=True))
    t = S.bits_to_flux(S.bits_525(blocks), F.QIC525.cell_s, RNG)
    cap = os.path.join(TMP, "q525_var.bin")
    S.write_sigrok(cap, t, 24e6)
    out = os.path.join(TMP, "q525_var.tap")
    cli(["run", cap, "--format", "qic525", "--samplerate", "24e6", "-o", out, "-q"])
    exp = [("record", r) for r in recs[:3]] + [("tapemark", b"")] + [("record", r) for r in recs[3:]] + [("tapemark", b"")]
    expect_records(out, exp)
    print("QIC-525 variable: OK")


def test_qic150():
    files = [payload(512 * 25, 20), payload(512 * 7, 21)]
    items = [("rec", files[0]), ("fm", b""), ("rec", files[1]), ("fm", b"")]
    bits = S.bits_150(items, track=0)
    t = S.bits_to_flux(bits, F.QIC150.cell_s, RNG, jitter=0.05)
    cap = os.path.join(TMP, "q150.bin")
    S.write_sigrok(cap, t, 24e6)
    out = os.path.join(TMP, "q150.tap")
    cli(["run", cap, "--format", "qic150", "--samplerate", "24e6", "-o", out, "-q"])
    exp = []
    for fd in files:
        exp += [("record", fd[i:i + 512]) for i in range(0, len(fd), 512)] + [("tapemark", b"")]
    expect_records(out, exp)
    print("QIC-150: OK")


def test_qic525_reverse_read():
    """Forced-read mode: track read with tape moving opposite to the recording direction."""
    files = [payload(512 * 28, 30)]
    blocks = S.framed_525(S.physical_525([("rec", files[0]), ("fm", b"")], variable=False))
    t = S.bits_to_flux(S.bits_525(blocks), F.QIC525.cell_s, RNG)
    t_rev = np.sort(t[-1] - t) + 1e-4          # time-mirrored, as a reverse pass would see it
    cap = os.path.join(TMP, "q525_rev.bin")
    S.write_sigrok(cap, t_rev, 24e6)
    out = os.path.join(TMP, "q525_rev.tap")
    cli(["run", cap + ":rev", "--format", "qic525", "--samplerate", "24e6", "-o", out, "-q"])
    exp = [("record", files[0][i:i + 512]) for i in range(0, len(files[0]), 512)] + [("tapemark", b"")]
    expect_records(out, exp)
    print("QIC-525 reverse-direction read: OK")


if __name__ == "__main__":
    test_qic525_reverse_read()
    test_qic525_fixed_with_damage_and_ecc()
    test_qic525_variable()
    test_qic150()
    print("all tests passed; temp files in", TMP)


def test_decode_progress():
    """decode_capture reports the fraction decoded after each chunk, ending at 1.0, without changing the result."""
    from qicflux.fluxio import open_flux
    from qicflux.pipeline import decode_capture
    files = [payload(512 * 25, 30)]
    bits = S.bits_150([("rec", files[0]), ("fm", b"")], track=0)
    t = S.bits_to_flux(bits, F.QIC150.cell_s, RNG, jitter=0.05)
    cap = os.path.join(TMP, "prog.bin")
    S.write_sigrok(cap, t, 24e6)
    seen = []
    kw = dict(samplerate=24e6, channel=0, chunk_samples=1 << 20)
    a = decode_capture(open_flux(cap, **kw), F.QIC150, log=lambda *x: None, progress=seen.append)
    b = decode_capture(open_flux(cap, **kw), F.QIC150, log=lambda *x: None)
    assert len(seen) > 2 and seen == sorted(seen) and seen[-1] == 1.0
    assert [(x.addr, x.crc_ok) for x in a] == [(x.addr, x.crc_ok) for x in b]


def test_qic150_at_12mhz():
    """12 MHz capture (about 10 samples per bit cell): the fallback rate when the analyzer drops out at 16 MHz."""
    files = [payload(512 * 30, 40)]
    bits = S.bits_150([("rec", files[0]), ("fm", b"")], track=0)
    t = S.bits_to_flux(bits, F.QIC150.cell_s, RNG, jitter=0.05)
    cap = os.path.join(TMP, "q150_12m.bin")
    S.write_sigrok(cap, t, 12e6)
    out = os.path.join(TMP, "q150_12m.tap")
    cli(["run", cap, "--format", "qic150", "--samplerate", "12e6", "-o", out, "-q"])
    expect_records(out, [("record", files[0][i:i + 512]) for i in range(0, len(files[0]), 512)] + [("tapemark", b"")])
