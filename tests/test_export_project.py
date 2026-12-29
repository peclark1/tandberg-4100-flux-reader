"""tools/export_project.py on a synthetic two-track project whose block numbers run on across tracks."""
import json
import os
import sqlite3
import subprocess
import sys

import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from qicflux import formats as F, synth as S  # noqa: E402
from qicflux.simh import read_tap  # noqa: E402
from qicrecover.drive import Cartridge  # noqa: E402


def test_export_two_tracks(tmp_path):
    rng = np.random.default_rng(7)
    data = rng.integers(0, 256, 512 * 60, dtype=np.uint8).tobytes()
    blocks = [data[i:i + 512] for i in range(0, len(data), 512)]
    # track 0 holds blocks 1..40; track 1 repeats 39, 40 at its start, then 41..60 and a filemark (61)
    t0 = S.bits_150([("rec", b"".join(blocks[:40]))], track=0, start=1)
    t1 = S.bits_150([("rec", b"".join(blocks[38:])), ("fm", b"")], track=1, start=39)
    P = tmp_path / "proj"
    (P / "passes").mkdir(parents=True)
    caps = []
    for i, bits in enumerate((t0, t1)):
        t = S.bits_to_flux(bits, F.QIC120.cell_s, rng, jitter=0.04)
        if i == 1:
            t = S.damage(t, t[-1] * 0.5, 600 * F.QIC120.cell_s, rng)   # one block lost on track 1
        cap = str(P / "passes" / f"pass{i + 1:04d}.cap")
        idx = np.rint(t * 16e6).astype(np.int64) + 100    # the drive's RPLSTST: one short pulse per flux
        sig = np.zeros(idx[-1] + 200, dtype=np.uint8)       # transition, as sigrok records it on D0
        sig[idx] = 1
        sig[idx + 1] = 1
        sig.tofile(cap)
        caps.append(cap)
    cart = Cartridge(format="QIC-120", tracks=15, blocks_per_track=100, track_length=1000, lead_in=10,
                     counts_per_block=2.7, block_bytes=512)
    json.dump({"cartridge": cart.to_dict(), "track_base": {"0": 0, "1": 38}}, open(P / "project.json", "w"))
    db = sqlite3.connect(P / "blocks.sqlite")
    db.execute("create table passes(id, kind, track, direction, capture)")
    db.execute("insert into passes values(1, 'survey', 0, ?, ?)", (cart.direction(0), caps[0]))
    # a real reverse-track capture is stored in recording order (the drive reads it in its own direction)
    db.execute("insert into passes values(2, 'survey', 1, ?, ?)", (cart.direction(1), caps[1]))
    db.commit()
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "export_project.py"), str(P)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    got = [(k, d, bad) for k, d, bad in read_tap(str(P / "export" / "tape.tap")) if k != "eom"]
    recs = [x for x in got if x[0] == "record"]
    assert len(recs) == 60 and got[-1][0] == "tapemark"
    good = sum(1 for (k, d, bad), want in zip(recs, blocks) if not bad and d == want)
    assert good >= 58                                   # all but the damaged one (and maybe a neighbour)
    rep = open(P / "export" / "report.txt").read()
    assert "tapemarks (" in rep and "blocks rebuilt rather than read cleanly" in rep
    man = open(P / "export" / "blocks.csv").read().splitlines()
    assert man[0].startswith("tape_block,") and len(man) > 10
    assert "track 1 block" in rep


def test_other_reads_of_the_same_cartridge_are_pooled(tmp_path):
    test_export_two_tracks(tmp_path)                    # builds tmp_path/proj and exports it
    import shutil
    shutil.copytree(tmp_path / "proj", tmp_path / "proj2", ignore=shutil.ignore_patterns("export"))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "export_project.py"), str(tmp_path / "proj2")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "other reads of this cartridge" in r.stdout and "proj:" in open(
        tmp_path / "proj2" / "export" / "report.txt").read()
    assert json.load(open(tmp_path / "proj2" / "project.json"))["fingerprint"]


def test_compare_projects_of_the_same_cartridge(tmp_path):
    import shutil
    test_export_two_tracks(tmp_path)
    shutil.copytree(tmp_path / "proj", tmp_path / "proj2", ignore=shutil.ignore_patterns("export"))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "compare_projects.py"),
                        str(tmp_path / "proj"), str(tmp_path / "proj2")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "same" in r.stdout and "DIFFERENT" not in r.stdout


def test_label_sections_and_regroup():
    """IBM-labelled files: data length checked against the trailer, records rebuilt in the labelled block size
    (SAVSYS volume 2, 2026-12-29: EOF1 block counts x 24,576 bytes matched every data file exactly)."""
    from qicflux.assemble import Item
    from qicrecover.export import label_sections, regroup

    def lab(text):
        return Item("record", text.ljust(80).encode("cp037") + bytes(432))
    tm = Item("tapemark")
    hdr1 = "HDR1QSS1.L2924.A02   SAVSYS00020009000100 94250 999990000000IBMOS400"
    hdr2 = "HDR2U0204800000"
    eof1 = "EOF1QSS1.L2924.A02   SAVSYS00020009000100 94250 999990000003IBMOS400"
    data = [Item("record", bytes([k]) * 512, k == 5) for k in range(12)]       # 3 blocks of 2,048 bytes
    items = [lab(hdr1), lab(hdr2), tm] + data + [tm, lab(eof1), lab("EOF2U0204800000"), tm, Item("eod")]
    secs, _ = label_sections(items)
    assert len(secs) == 1 and secs[0]["block"] == 2048 and secs[0]["count"] == 3 and secs[0]["bytes"] == 6144
    out = regroup(items, secs, lambda sec: sec["block"])
    recs = [it for it in out if it.kind == "record"]
    assert [len(r.data) for r in recs] == [512, 512, 2048, 2048, 2048, 512, 512]
    assert [r.bad for r in recs] == [False, False, False, True, False, False, False]
    assert recs[3].data[512:1024] == bytes([5]) * 512
