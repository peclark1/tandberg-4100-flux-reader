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
    assert all(r.passes <= r.budget + 2 for r in e.regions)
    assert not d.moving()


def test_capture_death_stops_tape():
    d, e = make()
    e.setup(True)
    d.analyzer_dropout = 1000.0       # capture dies almost at once
    with pytest.raises(Interlock):
        e.survey([0])
    assert not d.moving()


def test_stop_request():
    d, e = make()
    e.setup(True)
    from qicrecover.engine import Stopped
    e.request_stop()                  # survey() clears the flag at its start, so test the motion layer directly
    with pytest.raises(Stopped):
        e._pass("survey", 0, "forward", None, None, "test")
    assert not d.moving()
