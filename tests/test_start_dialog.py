"""Start window helpers: project list, folder-safe names (no display needed)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from qicrecover.gui.start import by_id_label, clean_name, projects  # noqa: E402


def test_clean_name():
    assert clean_name("  cart-017 backup 1991 ") == "cart-017 backup 1991"
    assert clean_name("tape #3 / Bob's") == "tape -3 - Bob-s"
    assert clean_name("...") == ""


def test_projects_lists_newest_first(tmp_path):
    for i, (name, meta) in enumerate((("old", {"cartridge": {"format": "QIC-120"}, "track_done": [0, 1]}),
                                      ("new", {"cartridge": None}))):
        d = tmp_path / name
        d.mkdir()
        (d / "project.json").write_text(json.dumps(meta))
        os.utime(d / "project.json", (1_000_000 + i * 100, 1_000_000 + i * 100))
    (tmp_path / "not-a-project").mkdir()
    got = projects(str(tmp_path))
    assert [os.path.basename(p) for _, p in got] == ["new", "old"]
    assert "QIC-120, 2 tracks read" in got[1][0] and "not set up" in got[0][0]


def test_by_id_label():
    assert by_id_label("usb-FTDI_FT232R_USB_UART_ABBL9PZO-if00-port0") == "FTDI FT232R USB UART, serial ABBL9PZO"
    assert by_id_label("usb-Prolific_PL2303-if00-port0") == "Prolific PL2303"
    assert by_id_label("something-else") == "something-else"
