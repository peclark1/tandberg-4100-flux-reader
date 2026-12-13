"""Engine + simulator: survey, map, plan, re-read, and the interlocks."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qicrecover.engine import BAD, Engine, Interlock, Settings  # noqa: E402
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
