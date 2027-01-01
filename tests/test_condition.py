"""Condition monitor, quality layer, manual whole-track reads, read cost estimates and the first look."""
import os
import random
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qicrecover import condition as cond  # noqa: E402
from qicrecover.engine import Engine, Interlock, Settings  # noqa: E402
from qicrecover.sim import SimDrive  # noqa: E402


def make(**kw):
    d = SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0, **kw)
    s = Settings(min_rest_s=2, reverse_rest_s=3)
    return d, Engine(d, tempfile.mkdtemp(), settings=s)


def samples(n, before, now, rng, where=None):
    out = []
    for i in range(n):
        drop = where is None or where[0] <= i < where[1]
        out.append((i * 3.0, i, rng.gauss(before, 2), rng.gauss(now if drop else before, 2)))
    return out


def test_compare_steady_everywhere_and_local():
    rng = random.Random(4)
    assert cond.compare(samples(20, 30, 10, rng)) is None                     # too few to judge
    c = cond.compare(samples(400, 30, 29, rng))
    assert c and not c["warn"]
    c = cond.compare(samples(400, 30, 18, rng))
    assert c["warn"] and c["likely"] == "head" and c["spread"] == "everywhere"
    c = cond.compare(samples(400, 30, 8, rng, where=(0, 260)))              # lower over 2/3 of the pass
    assert c["warn"] and c["likely"] == "head"
    c = cond.compare(samples(600, 30, 4, rng, where=(250, 450)))            # one stretch only
    assert c["warn"] and c["likely"] == "tape" and 200 <= c["blocks"][0] <= 300 and 400 <= c["blocks"][1] <= 500
    assert "blocks" in cond.advice(c, 3, "the previous read")


def test_compare_tracks():
    assert cond.compare_tracks(30, []) is None
    assert not cond.compare_tracks(29, [30, 31])["warn"]
    assert cond.compare_tracks(20, [30, 31])["warn"]


def test_head_fouling_pauses_the_plan_and_needs_acknowledging():
    d, e = make()
    e.setup(True)
    e.survey()
    assert e.condition is None, e.condition                   # a clean head: no warning in the survey
    e.make_plan(budget=3)
    d.head_fouling_after = d.total_passes                      # oxide on the head from the next pass on
    s = e.run_plan()
    assert s["condition"] and s["condition"]["likely"] == "head"
    assert e.interrupted == "run_plan" and s["plan_pending"] > 0          # paused after that pass
    assert e.act["phase"] == "condition"
    with pytest.raises(Interlock):
        e.run_plan()
    with pytest.raises(Interlock):
        e.manual_track(e.regions[0].track)
    e.ack_condition()
    assert e.summary()["condition"] is None
    e.run_plan()                                               # goes on once acknowledged
    assert not d.moving()


def test_head_fouling_in_the_survey():
    d, e = make(head_fouling_after=6)
    e.setup(True)
    e.survey()
    assert e.condition and e.interrupted == "survey"
    assert e.condition["since"].startswith("track")


def test_condition_kept_across_restart():
    d, e = make()
    e.setup(True)
    e.survey()
    e.make_plan(budget=3)
    d.head_fouling_after = d.total_passes
    e.run_plan()
    e2 = Engine(d, e.dir, settings=e.s)
    assert e2.summary()["condition"]
    assert e2.qhist and e2.survey_q


def test_quality_layer():
    d, e = make()
    e.setup(True)
    e.survey()
    m = e.map_data(quality=True)
    q = m["quality"]
    assert q["ref"] and 30 < q["ref"] < 45
    written = [t for t in range(e.cart.tracks) if t not in e.track_blank]
    assert all(any(v >= 0 for v in q["tracks"][t]) for t in written)
    assert all(v < 0 for t in e.track_blank for v in q["tracks"][t])
    assert "quality" not in e.map_data()
    assert e.map_data(quality=True)["quality"] is q             # cached until the next pass


def test_manual_track_and_estimate():
    d, e = make()
    e.setup(True)
    e.survey()
    r = max(e.regions, key=lambda r: e._unrecovered(r))
    est = e.estimate_read(track=r.track, passes=2)
    assert est["starts"] >= 2 and est["feet"] > 0 and est["seconds"] > 0
    est1 = e.estimate_read(region=r.id, passes=1)
    assert 0 < est1["travel_counts"] < est["travel_counts"]
    live = [x for x in e.regions if x.track == r.track and e._unrecovered(x)]
    before = [x.passes for x in live]
    res = e.manual_track(r.track, passes=1)
    assert res["passes"] == 1 and res["quality"] and res["quality"]["n"] > 100
    assert [x.passes for x in live] == [p + 1 for p in before]
    assert not d.moving()
    blank = sorted(e.track_blank)[0]
    with pytest.raises(Interlock):
        e.manual_track(blank)


def test_first_look():
    d, e = make()
    e.setup(True)
    res = e.first_look()
    assert res["read"] > 50 and res["quality"] and not d.moving()
    assert d.position() < e.cart.lead_in + 300 * e.cart.counts_per_block
    assert e.summary()["first_look"]["read"] == res["read"]
    assert not e.spacing_learned                       # too short to learn the cartridge's block spacing from
    e.survey()
    assert e.summary()["survey_complete"]


def test_replan_after_manual_reads_gives_more_attempts():
    d, e = make()
    e.setup(True)
    e.survey()
    e.make_plan(budget=1)
    e.run_plan()
    left = [r for r in e.regions if e._unrecovered(r)]
    assert left and e.make_plan(budget=1) == []          # budget used up
    steps = e.make_plan(extra=2)
    assert steps and all(r.budget == r.passes + 2 for r in e.regions)


def test_pass_numbers_never_reused_after_a_gap():
    """2026-12-31: a pass that failed before it was recorded left a gap; after a restart the next pass got a
    number already in the table (UNIQUE constraint failed: passes.id)."""
    d, e = make()
    e.setup(True)
    e.survey([0])
    top = e.db.execute("select max(id) from passes").fetchone()[0]
    e.db.execute("insert into passes(id, kind, track, direction) values (?, 'reread', 0, 'forward')", (top + 2,))
    e.db.commit()
    e2 = Engine(d, e.dir, settings=e.s)
    e2.setup(True)
    e2.survey([1])
    ids = [r[0] for r in e2.db.execute("select id from passes order by id")]
    assert len(ids) == len(set(ids)) and max(ids) > top + 2


def test_manual_span_reads_regions_together():
    d, e = make()
    e.setup(True)
    e.survey()
    by = {}
    for r in e.regions:
        if e._unrecovered(r):
            by.setdefault(r.track, []).append(r)
    t, regs = max(by.items(), key=lambda kv: len(kv[1]))
    pick = [regs[0].id, regs[-1].id]
    est = e.estimate_read(regions=pick, passes=1)
    assert est and est["starts"] >= 1
    inside = [r for r in regs if r.start >= regs[0].start and r.end <= regs[-1].end]
    before = [r.passes for r in inside]
    res = e.manual_span(pick, passes=1)
    assert res["passes"] == 1 and [r.passes for r in inside] == [p + 1 for p in before]
    other = next(r for r in e.regions if r.track != t)
    with pytest.raises(Interlock):
        e.manual_span([regs[0].id, other.id])


def test_no_separate_approach_when_the_head_is_already_on_the_way():
    """2026-12-31: head before the region in the direction of the read - one pass, no stop before the region."""
    d, e = make()
    e.setup(True)
    e.survey([0, 1])
    r = max((x for x in e.regions if x.track == 0 and e._unrecovered(x)), key=lambda x: x.start)
    d.pos = 0.0                                  # park near BOT: track 0 is read forward, the region is ahead
    n0 = e.db.execute("select count(*) from passes").fetchone()[0]
    e.last_pos = 0.0
    assert e.estimate_read(region=r.id)["starts"] == 1
    e.manual_reread(r.id, passes=1)
    kinds = [k for (k,) in e.db.execute("select kind from passes order by id")][n0:]
    assert kinds == ["reread"], kinds


def test_move_to_a_block():
    d, e = make()
    e.setup(True)
    e.survey([0, 1])
    target = e._seen_position(1, 700)
    res = e.move_to(1, 700)
    assert abs(res["position"] - target) < 200 and not d.moving()
    res2 = e.move_to(0, 100)
    assert res2["position"] < res["position"] and not d.moving()


def test_seen_addr_inverts_seen_position():
    d, e = make()
    e.setup(True)
    e.survey([0, 1])
    for t in (0, 1):
        for a in (50, 700, 1400):
            assert abs(e._seen_addr(t, e._seen_position(t, a) + 1) - a) <= 1


def test_short_move_backs_off_first():
    """2027-01-01: a move shorter than the drive's stopping distance overshoots whatever the target; the
    tape backs off and comes at it at full speed instead."""
    d, e = make()
    e.setup(True)
    e.survey([0, 1])
    e.move_to(0, 700)
    n0 = e.db.execute("select count(*) from passes").fetchone()[0]
    res = e.move_to(0, 760)
    n1 = e.db.execute("select count(*) from passes").fetchone()[0]
    assert n1 - n0 >= 2 and abs(res["position"] - res["target"]) < 200 and not d.moving()


def test_sweep_plan_saves_travel_and_reads_everything():
    """2027-01-01: elevator order + nearby regions merged - less travel, fewer starts, same reads."""
    d, e = make()
    e.setup(True)
    e.survey()
    e.s.whole_track = "never"
    e.s.plan_order = "track"
    classic = e.make_plan(budget=2)
    e.s.plan_order = "sweep"
    plan = e.make_plan(budget=2)
    c0, c1 = e._plan_cost(classic), e._plan_cost(plan)
    assert c1["feet"] < c0["feet"] and c1["starts"] < c0["starts"], (c0, c1)
    want = sorted(st["region"] for st in classic)
    got = sorted([st["region"] for st in plan if st["kind"] == "region"] +
                 [x for st in plan if st["kind"] == "span" for x in st["regions"]])
    assert got == want                                  # every attempt of every region is still there
    rounds = [st for st in plan if st["kind"] != "track"]
    fw = [st["start"] for st in rounds[:10] if st["direction"] == "forward"]
    assert fw == sorted(fw) or len(fw) < 2
    e.run_plan()
    assert all(st["status"] != "pending" for st in e.plan) and not d.moving()


def test_damaged_block_with_impossible_number_is_not_counted():
    """2027-01-01, 1989 SAVSYS vol 2: failed reads numbered 48,280 (track 1) and 22,055 (track 7) on a tape of
    17,414 blocks per track became regions pinned to the map's edge that no pass ever reached."""
    from qicrecover.engine import BAD, UNREAD
    d, e = make()
    e.setup(True)
    e.survey()
    bpt = e.cart.blocks_per_track
    t = 1 if 1 not in e.track_blank else 0
    with e.blocks_lock:
        e.blocks[(t, bpt * 3)] = {"state": BAD, "reads": 3, "fails": [], "src": "flux"}
    e.build_map()
    assert not any(r.track == t and bpt * 3 in r.addrs for r in e.regions)
    assert e.blocks[(t, bpt * 3)]["state"] == UNREAD
    rows = e.map_data()["rows"][t]
    assert all(s + n - 1 < bpt * 2 for s, n, _ in rows)
