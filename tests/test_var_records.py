"""Variable-length records rebuilt from Tandberg control blocks (SAVSYS 1994 volume 2, 2026-12-29)."""
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qicflux import formats as F  # noqa: E402
from qicflux.assemble import has_var_records, logical_var, var_control  # noqa: E402


def ctl(a, n, seq, ok=True):
    d = bytes([1]) + n.to_bytes(2, "big") + seq.to_bytes(3, "big") + bytes(506)
    return NS(addr=a, data=d, crc_ok=ok, filemark=False, btype=F.CN_CONTROL if ok else 0xF)


def dat(a, fill, ok=True):
    return NS(addr=a, data=bytes([fill]) * 512, crc_ok=ok, filemark=False, btype=F.CN_NORMAL)


def fm(a):
    return NS(addr=a, data=b"\xff" * 512, crc_ok=True, filemark=True, btype=F.CN_NORMAL)


def tape(blocks):
    return {b.addr: b for b in blocks}


def test_records_from_control_blocks():
    by = tape([ctl(1, 80, 1), dat(2, 0xC1), fm(3), ctl(4, 1024, 2), dat(5, 1), dat(6, 2), ctl(7, 600, 3),
               dat(8, 3), dat(9, 4), fm(10)])
    assert has_var_records(by) and var_control(by[1]) == (80, 1)
    items, dec = logical_var(by, log=lambda *x: None)
    kinds = [(it.kind, len(it.data), it.bad) for it in items]
    assert kinds == [("record", 80, False), ("tapemark", 0, False), ("record", 1024, False),
                     ("record", 600, False), ("tapemark", 0, False), ("eod", 0, False)]
    assert items[3].data == bytes([3]) * 512 + bytes([4]) * 88
    assert dec == []


def test_unreadable_control_block_fits_the_files_record_size():
    by = tape([ctl(1, 1024, 1), dat(2, 1), dat(3, 2), ctl(4, 1024, 2, ok=False), dat(5, 3), dat(6, 4),
               ctl(7, 1024, 3), dat(8, 5), dat(9, 6), fm(10)])
    items, dec = logical_var(by, log=lambda *x: None, guess_size=lambda a: 1024)
    recs = [it for it in items if it.kind == "record"]
    assert [len(r.data) for r in recs] == [1024, 1024, 1024]
    assert [r.bad for r in recs] == [False, True, False]
    assert recs[1].data == bytes([3]) * 512 + bytes([4]) * 512
    assert len(dec) == 1 and "fit" in dec[0]["what"]


def test_unreadable_control_block_that_does_not_fit_is_left_as_blocks():
    by = tape([ctl(1, 1024, 1), dat(2, 1), dat(3, 2), ctl(4, 700, 2, ok=False), dat(5, 3), dat(6, 4),
               ctl(7, 1024, 3), dat(8, 5), dat(9, 6), fm(10)])
    items, dec = logical_var(by, log=lambda *x: None, guess_size=lambda a: 2048)
    recs = [it for it in items if it.kind == "record"]
    assert [len(r.data) for r in recs] == [1024, 512, 512, 512, 1024]
    assert [r.bad for r in recs] == [False, True, True, True, False]
    assert len(dec) == 1 and dec[0]["missing_records"] == 1


def test_odd_block_inside_a_record_confirmed_by_the_next_control_block():
    """SAVSYS 1994 vol 1 block 87783: a repaired data block came back with block type 14."""
    odd = NS(addr=6, data=bytes([9]) * 512, crc_ok=True, filemark=False, btype=14)
    by = tape([ctl(1, 1024, 1), dat(2, 1), dat(3, 2), ctl(4, 1024, 2), dat(5, 3), odd, ctl(7, 1024, 3),
               dat(8, 5), dat(9, 6), fm(10)])
    items, dec = logical_var(by, log=lambda *x: None)
    recs = [it for it in items if it.kind == "record"]
    assert [len(r.data) for r in recs] == [1024, 1024, 1024]
    assert [r.bad for r in recs] == [False, True, False]
    assert len(dec) == 1 and "confirms" in dec[0]["what"]
