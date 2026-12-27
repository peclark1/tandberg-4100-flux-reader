from types import SimpleNamespace as B
from qicrecover.real import index_blocks


def blk(track, addr, ok=True):
    return B(track=track, addr=addr, crc_ok=ok)


def test_numbering_continues_across_tracks():
    base = {0: 0}
    out, note = index_blocks([blk(1, 17164), blk(1, 17165), blk(1, 17200), blk(1, 1036287, ok=False)], 1, base,
                             from_start=True)
    assert base[1] == 17163
    assert [b.addr for b in out] == [1, 2, 37]          # junk failed block dropped
    assert note == ""


def test_other_track_good_block_dropped():
    base = {}
    out, note = index_blocks([blk(2, 40000), blk(2, 40001), blk(1, 20000)], 2, base, from_start=True)
    assert [b.addr for b in out] == [1, 2] and "another track" in note


def test_b0_not_a_track_number_is_ignored():
    base = {}
    out, note = index_blocks([blk(0, 500), blk(0, 501), blk(0, 502)], 3, base, from_start=True)
    assert [b.addr for b in out] == [1, 2, 3] and "ignored" in note


def test_track0_keeps_numbers():
    base = {}
    out, _ = index_blocks([blk(0, 5), blk(0, 6)], 0, base)
    assert [b.addr for b in out] == [5, 6]


def test_base_from_previous_track_when_resumed_mid_track():
    base, top = {0: 0}, {}
    index_blocks([blk(0, 17000), blk(0, 17163)], 0, base, top)
    out, _ = index_blocks([blk(1, 25000), blk(1, 25001)], 1, base, top)   # not from the start
    assert base[1] == 17163 and [b.addr for b in out] == [7837, 7838] and top[1] == 25001


def test_unknown_numbering_reads_nothing():
    out, note = index_blocks([blk(5, 90000)], 5, {}, {})
    assert out == [] and "not known" in note
