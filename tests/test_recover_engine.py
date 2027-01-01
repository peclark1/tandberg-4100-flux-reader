"""Engine + simulator: survey, map, plan, re-read, and the interlocks."""
import math
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qicrecover.engine import BAD, GOOD, RECOVERED, Engine, Interlock, Settings  # noqa: E402
from qicrecover.sim import SimDrive  # noqa: E402


def make(**kw):
    d = SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0, **kw)
    s = Settings(min_rest_s=2, reverse_rest_s=3)
    return d, Engine(d, tempfile.mkdtemp(), settings=s)


def test_requires_write_protect():
    _, e = make()
    with pytest.raises(Interlock):
        e.setup(False)


def test_survey_map_and_reread_improve():
    d, e = make()
    e.setup(True)
    s1 = e.survey()
    assert s1["blocks"]["bad"] > 0 and s1["tracks_blank"]
    assert any(r.start < 2000 for r in e.regions), "brake-band zone should show up near BOT"
    e.make_plan(budget=2)
    s2 = e.run_plan()
    assert s2["blocks"]["bad"] < s1["blocks"]["bad"]
    assert all(r.passes <= r.budget for r in e.regions)
    assert not d.moving()


def test_capture_death_stops_tape():
    d, e = make()
    e.setup(True)
    d.analyzer_dropout = 1000.0       # capture dies almost at once
    e.survey([0])
    assert e.interrupted == "survey" and e.state == "paused"
    assert not d.moving()


def test_slip_lock_jog_retry():
    d, e = make(slip_after_passes=3)
    e.setup(True)
    e.survey()                        # goes slack after a few passes -> slip safety stop
    assert e.slip_lock and e.interrupted == "survey"
    with pytest.raises(Interlock):
        e.run_plan()                  # automatic reading refused while locked
    for i in range(8):
        e.jog("reverse" if i % 2 == 0 else "forward", 2.0)   # slow jogs take up the slack
    assert d.slack == 0
    e.retry()
    assert e.slip_lock is None and e.summary()["survey_complete"]
    assert not d.moving()


def test_head_offsets_in_plan_and_block_info():
    d, e = make()
    e.s.vary_head_offset = True                      # off by default since 2026-12-27
    e.setup(True)
    e.survey()
    plan = e.make_plan(budget=3)
    assert {p["offset"] for p in plan} >= {0, 1, -1}
    e.run_plan()
    r = e.regions[0] if e.regions else None
    info = e.block_info(0, 0, 1499)
    assert info["reads"] and info["state"] in ("bad", "recovered", "good")


def test_stop_request():
    d, e = make()
    e.setup(True)
    from qicrecover.engine import Stopped
    e.request_stop()                  # survey() clears the flag at its start, so test the motion layer directly
    with pytest.raises(Stopped):
        e._pass("survey", 0, "forward", None, None, "test")
    assert not d.moving()


def test_pause_between_passes_and_estimate():
    d, e = make()
    e.setup(True)
    assert e.estimate()["survey_s"] > 0
    e.request_pause()                 # survey() clears it at start: pause from inside the first rest instead
    orig = e._rest_if_needed

    def rest_then_pause(direction):
        e.request_pause()
        orig(direction)
    e._rest_if_needed = rest_then_pause
    s = e.survey()
    assert e.interrupted == "survey" and s["tracks_done"] == [0]   # first track finished, then paused
    assert not d.moving()


def test_alignment_finds_written_offset_and_skips_region():
    d = SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0, write_offset=1)
    e = Engine(d, tempfile.mkdtemp(), settings=Settings(min_rest_s=2, reverse_rest_s=3))
    e.setup(True)
    e.survey()
    # a region with room on its approach side
    r = next(r for r in e.regions if r.start > 2500 and r.end < e.cart.track_length - 2500)
    before = r.passes
    res = e.measure_alignment(r.id)
    assert res["complete"] and res["best"] == 1, res
    assert r.passes == before                     # the sweep never counts as a re-read of the region
    # no alignment pass may cross the region
    rows = e.db.execute("select start_pos, end_pos from passes where kind='align'").fetchall()
    assert rows and all(not (min(a, b) <= r.end and max(a, b) >= r.start) for a, b in rows)
    assert not d.moving()


def test_manual_reread_budget_and_result():
    d, e = make()
    e.setup(True)
    e.survey()
    r = e.regions[0]
    r.budget = r.passes                            # budget already used
    with pytest.raises(Interlock):
        e.manual_reread(r.id, passes=1)
    out = e.manual_reread(r.id, passes=2, offset=1, confirm_over_budget=True)
    assert out["passes"] >= 1 and out["still_bad"] + out["recovered"] >= 0
    offs = e.db.execute("select distinct head_offset from passes where kind='reread'").fetchall()
    assert (1,) in offs
    assert not d.moving()


def test_resumed_project_needs_setup_again():
    d, e = make()
    e.setup(True)
    e.survey(tracks=[0])
    d2 = SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0)
    e2 = Engine(d2, e.dir, settings=Settings(min_rest_s=2, reverse_rest_s=3))
    assert e2.cart is not None and not e2.summary()["has_cartridge"]
    assert 0 in e2.track_done                       # the work done so far is kept
    with pytest.raises(Interlock, match="run setup first"):
        e2.survey()
    e2.setup(True)
    assert e2.summary()["has_cartridge"]


def test_retry_after_capture_death_does_not_rewind():
    import os
    d, e = make()
    e.setup(True)
    d.analyzer_dropout = 1e9                    # the capture dies as soon as the tape moves
    e.survey()
    assert e.interrupted == "survey" and not e.slip_lock
    d.analyzer_dropout = 0
    mlog = os.path.join(e.dir, "motion.log")
    before = open(mlog).read()
    e.retry()                                   # default: no wind back to BOT after a non-slip stop
    after = open(mlog).read()[len(before):]
    assert "re-zero" not in after and "survey track 0" in after
    assert e.summary()["survey_complete"]


def test_capture_dropout_resumes_in_place_and_marks_the_gap():
    import os
    d, e = make()
    e.setup(True)
    mid = d.cart.block_position(0, 700)
    d.die_at = mid                              # the capture dies once, halfway along track 0
    e.survey(tracks=[0])
    assert e.interrupted is None and 0 in e.track_done      # no safety stop
    log = open(os.path.join(e.dir, "motion.log")).read()
    assert "resumed after capture dropout 1" in log
    assert "re-zero" not in log and log.count("survey track 0") == 2   # carried on; no rewind, no restart
    st = {a: b["state"] for (t, a), b in e.blocks.items() if t == 0}
    missing = [a for a, b in e.blocks.items() if b.get("src") == "missing"]
    assert missing, "the stretch that passed while nothing recorded is marked bad"
    assert all(abs(a[1] - 700) < 200 for a in missing)        # ... and only there
    assert st[0] in (GOOD, RECOVERED) and st[1400] in (GOOD, RECOVERED)   # both sides of the gap were read
    e.build_map()
    assert any(r.track == 0 and min(r.addrs) <= missing[0][1] <= max(r.addrs) for r in e.regions)


def test_resumes_are_limited():
    d, e = make()
    e.setup(True)
    d.analyzer_dropout = 1e9                    # the capture dies every time
    e.survey(tracks=[0])
    assert e.interrupted == "survey"
    import os
    assert open(os.path.join(e.dir, "motion.log")).read().count("resumed after capture dropout") == 3


def test_slip_check_uses_where_the_survey_saw_the_blocks():
    """2026-12-27: a short re-read pass across rewritten blocks (every later block ~44 counts further on than
    the nominal layout) tripped the slip check on the real drive."""
    from qicrecover.drive import Reading
    d, e = make()
    e.setup(True)
    e.s.slip_limit_counts, e.s.slip_limit_frac, e.s.first_read_limit_frac = 20.0, 0.02, 0.02  # old tight limits
    track, step = 0, 2.68
    real = {a: e.cart.block_position(track, a) + (44 if a >= 250 else 0) for a in range(200, 300)}

    def pass_(offset=0.0, drift=0.0, odd_last=False):
        rds = [Reading(track=track, addr=a, position=real[a], ok=True, bad_bytes=[], source="flux", quality=30.0,
                       counter=real[a] + offset + drift * (a - 200) / 100) for a in range(200, 300)]
        if odd_last:
            rds[-1] = Reading(track=track, addr=299, position=0, ok=True, bad_bytes=[], source="flux", quality=30.0,
                              counter=real[299] + offset + 200)
        return rds

    e.seen_at.clear()
    with pytest.raises(Interlock):                 # nominal layout only: the rewrite looks like slip
        e._slip_check(pass_(), track)
    e.seen_at.update({(track, a): v for a, v in real.items()})   # where the survey saw the blocks
    e._slip_check(pass_(offset=-15), track)        # re-read: same layout, different zero -> fine
    e._slip_check(pass_(odd_last=True), track)     # one odd reading at the end -> fine
    with pytest.raises(Interlock):                 # real slip: 60 counts over the pass -> caught
        e._slip_check(pass_(drift=60), track)


def test_lone_failed_block_outside_the_good_range_is_not_damage():
    """2026-12-27: a "block 0" decoded once near BOT (CRC bad, quality 0); a later pass over that stretch
    found nothing, so it could never be recovered."""
    from qicrecover.engine import UNREAD
    d, e = make()
    e.setup(True)
    e.survey(tracks=[0])
    good = [a for (t, a), b in e.blocks.items() if t == 0 and b["state"] in (GOOD, RECOVERED)]
    lo, hi = min(good), max(good)
    for (t, a), b in list(e.blocks.items()):          # a clean track, so only our test blocks are damaged
        if t == 0 and b["state"] == BAD:
            b["state"] = GOOD
    e._merge(0, lo - 1, False, list(range(16)), "flux")            # lone phantom before the first good block
    for a in (hi + 1, hi + 2, hi + 3):                             # a real damaged tail: adjacent failures
        e._merge(0, a, False, list(range(16)), "flux")
    assert e._drop_doubtful(0) == [lo - 1]
    assert e.blocks[(0, lo - 1)]["state"] == UNREAD
    assert all(e.blocks[(0, a)]["state"] == BAD for a in (hi + 1, hi + 2, hi + 3))
    e._merge(0, lo - 1, False, list(range(16)), "flux")            # read (and failed) again: corroborated
    assert e._drop_doubtful(0) == [] and e.blocks[(0, lo - 1)]["state"] == BAD


def test_reload_drops_a_phantom_from_an_older_project():
    d, e = make()
    e.setup(True)
    e.survey(tracks=[0])
    hi = max(a for (t, a), b in e.blocks.items() if t == 0 and b["state"] in (GOOD, RECOVERED))
    ph = hi + 50                                                    # a lone phantom past the last good block
    with e.db_lock:                                                 # as stored by an older version
        e.db.execute("insert into readings(pass_id, track, addr, pos, ok, bad, source, quality, missing) "
                     "values(1, 0, ?, 0, 0, '[0,1,2]', 'flux', 0, 3)", (ph,))
        e.db.commit()
    e._merge(0, ph, False, [0, 1, 2], "flux")
    e.build_map()
    e.make_plan()
    assert any(ph in r.addrs for r in e.regions) and e.plan
    e._save()
    e2 = Engine(SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0), e.dir,
                settings=Settings(min_rest_s=2, reverse_rest_s=3))
    assert not any(ph in r.addrs for r in e2.regions)              # map rebuilt without it
    assert e2.plan == []                                            # plan to be made again


def test_first_track_spacing_is_learned_then_slip_still_caught():
    """2026-12-27: a QIC-120 cartridge from another drive, blocks spaced +2.7 % all along track 0."""
    from qicrecover.drive import Reading
    d, e = make()
    e.setup(True)
    e.s.slip_limit_counts, e.s.slip_limit_frac, e.s.first_read_limit_frac = 20.0, 0.02, 0.02  # old tight limits
    e.seen_at.clear()
    cpb0 = e.cart.counts_per_block

    def pass_(track, scale, creep=0.0, n=4000):
        return [Reading(track=track, addr=a, position=0, ok=True, bad_bytes=[], source="flux", quality=30.0,
                        counter=e.cart.lead_in + a * cpb0 * scale + creep * a * cpb0) for a in range(1, n)]
    e._slip_check(pass_(0, 1.027), 0)                       # first track: learned, not slip
    assert e.spacing_learned and abs(e.cart.counts_per_block / cpb0 - 1.027) < 0.002
    e._slip_check(pass_(2, 1.027), 2)                       # same spacing on a later track: fine
    with pytest.raises(Interlock):                          # counter creeping 5 % more: slip
        e._slip_check(pass_(2, 1.027, creep=0.05), 2)
    e2 = Engine(SimDrive(blocks_per_track=1500, speedup=1e6, analyzer_dropout=0), e.dir,
                settings=Settings(min_rest_s=2, reverse_rest_s=3))
    assert e2.spacing_learned and e2.cart.counts_per_block == e.cart.counts_per_block   # kept in the project


def test_cartridge_size_grows_to_what_the_tape_shows():
    d, e = make()
    e.setup(True)
    n0 = e.cart.blocks_per_track
    e._merge(0, n0 + 500, True, [], "flux")
    assert e._learn_size(ended_at_eot=e.cart.track_length + 3600)
    assert e.cart.blocks_per_track == n0 + 501


def test_each_track_has_its_own_shape_first_read_is_reference():
    """2026-12-27: every track ran up to ~2,400 counts off the even layout in its own shape, repeating on every
    pass. A first read is not stopped for that; a second read that departs from the first one is."""
    from qicrecover.drive import Reading
    d, e = make()
    e.setup(True)
    e.seen_at.clear()
    e.spacing_learned = True
    c = e.cart
    L = c.track_length

    def shape(x):
        return 0.15 * L * (x / L - 0.5)              # a ramp, like track 2: -7.5 % .. +7.5 % of the tape

    def rd(a, extra=0.0):
        x = c.block_position(1, a)
        return Reading(track=1, addr=a, position=0, ok=True, bad_bytes=[], source="flux", quality=30.0,
                       counter=x + shape(x) + extra * a)
    first = [rd(a) for a in range(c.blocks_per_track)]
    e._slip_check(first, 1)                          # first read of the track: its shape is not slip
    for r in first:
        e.seen_at[(1, r.addr)] = r.counter
    e._slip_check([rd(a) for a in range(c.blocks_per_track)], 1)      # the same shape again: fine
    with pytest.raises(Interlock):                   # real slip on the second read: caught
        e._slip_check([rd(a, extra=0.3) for a in range(c.blocks_per_track)], 1)


def test_whole_track_rereads():
    """Damaged tracks re-read in whole passes: one step per track and attempt, every region counted."""
    d, e = make()
    e.setup(True)
    s1 = e.survey()
    e.s.whole_track = "always"
    plan = e.make_plan(budget=2)
    damaged = {r.track for r in e.regions if r.unrecovered}
    assert plan and all(p["kind"] == "track" for p in plan)
    assert {p["track"] for p in plan} == damaged and len(plan) == 2 * len(damaged)
    s2 = e.run_plan()
    assert s2["blocks"]["bad"] < s1["blocks"]["bad"]
    assert all(r.passes <= r.budget for r in e.regions)
    assert not d.moving()


def test_whole_track_override_and_auto():
    d, e = make()
    e.setup(True)
    e.survey()
    damaged = sorted({r.track for r in e.regions if r.unrecovered})
    t = damaged[0]
    e.s.whole_track, e.s.whole_track_tracks = "never", str(t)
    plan = e.make_plan(budget=1)
    assert {p["track"] for p in plan if p["kind"] == "track"} == {t}
    assert all(p["track"] != t for p in plan if p["kind"] in ("region", "span"))
    e.s.whole_track, e.s.whole_track_tracks, e.s.whole_track_min_regions = "auto", "", 1
    plan = e.make_plan(budget=1)
    assert all(p["kind"] == "track" for p in plan)          # every damaged track has >= 1 region
    e.s.whole_track_min_regions, e.s.whole_track_travel_frac = 10_000, 10.0
    plan = e.make_plan(budget=1)
    assert all(p["kind"] in ("region", "span") for p in plan)


def test_stray_good_block_far_beyond_the_track_is_not_counted():
    """2026-12-28 SAVSYS vol 1: one false "good" block at track position ~49,269 (track ~17,760) grew
    blocks_per_track to 49,270 and, after a restart, 31,000 "missing" bad blocks. It must not count."""
    from qicrecover.engine import GOOD, UNREAD
    d, e = make()
    e.setup(True)
    e.survey()
    bpt = e.cart.blocks_per_track
    bad0 = e._counts()["bad"] if hasattr(e, "_counts") else None
    far = bpt + 30_000
    with e.blocks_lock:
        e.blocks[(0, far)] = {"state": GOOD, "reads": 1, "fails": [], "src": "flux"}
    e.cart.blocks_per_track = far + 1             # what the old _learn_size did
    e._mark_missing(0)                            # what a restart did: ~30,000 "missing"
    assert sum(1 for (t, a), b in e.blocks.items() if t == 0 and b.get("src") == "missing") > 20_000
    e._learn_size()
    assert e.blocks[(0, far)]["state"] == UNREAD and e.blocks[(0, far)]["doubtful"]
    assert not any(b.get("src") == "missing" and a > bpt for (t, a), b in e.blocks.items() if t == 0)
    assert e.cart.blocks_per_track <= bpt + 1


def test_plan_order_never_seen_first_and_round_by_round():
    """SAVSYS vol 1: whole-track rounds ran before any region step and a 302-block stretch the survey never
    captured (analyzer dropout) was never re-read before the tape gave out."""
    d, e = make()
    e.setup(True)
    e.survey()
    damaged = sorted({r.track for r in e.regions if r.unrecovered})
    assert len(damaged) >= 2
    t_whole, t_gap = damaged[0], damaged[-1]
    gap = [r for r in e.regions if r.track == t_gap and r.unrecovered][-1]
    with e.blocks_lock:
        for a in gap.addrs:
            e.blocks[(t_gap, a)]["src"] = "missing"
    e.s.whole_track, e.s.whole_track_tracks = "never", str(t_whole)
    plan = e.make_plan(budget=2)
    first = plan[0]
    assert first["kind"] == "region" and first["track"] == t_gap            # the never-seen stretch first
    assert e._region_by_id(first["region"]).addrs == gap.addrs
    seen, second = set(), None
    for i, st in enumerate(plan):
        key = st["region"] if st["kind"] == "region" else ("track", st["track"])
        if key in seen and second is None:
            second = i
        seen.add(key)
    first_track = min(i for i, st in enumerate(plan) if st["kind"] == "track")
    assert second is not None and first_track < second             # round 1 complete before any 2nd attempt


def test_noise_on_a_blank_track_is_not_damage():
    """2026-12-29, SAVSYS volume 2: the recording ended part-way along track 0; on track 1 the decoder found one
    garbled 'block', which became a damaged region and kept the survey going to track 2."""
    d, e = make()
    e.setup(True)
    e.survey([0])
    e._merge(1, 4321, False, [1, 2, 3], "flux")              # one CRC-failed reading on an otherwise blank track
    assert e._drop_doubtful(1) == [4321]
    assert e._track_empty(1)
    e.track_done.add(1)
    e._save()
    e2 = Engine(d, e.dir, settings=e.s)                       # reopened: track 1 is the end of the recording
    assert 1 in e2.track_blank and 14 in e2.track_blank
    assert not any(r.track == 1 for r in e2.regions)
