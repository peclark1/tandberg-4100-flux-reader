"""qicrecover GUI.

    python -m qicrecover.gui --sim [--project DIR]                 # simulated drive, no hardware
    python -m qicrecover.gui --real --serial /dev/ttyUSB0 --project DIR   # experimental
    python -m qicrecover.gui --connect 47401                       # attach to an engine already running

The GUI never moves the tape itself: it sends requests to the engine process, which owns every safety rule.
Closing the window, or the GUI crashing, stops the tape (the engine stops on disconnect).
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCursor
from PySide6.QtWidgets import (QApplication, QCheckBox, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
                               QVBoxLayout, QWidget)

from .conn import EngineConnection
from .tapemap import TapeMap

STEPS = [("setup", "1  Setup"), ("survey", "2  Survey pass"), ("map", "3  Damage map"),
         ("plan", "4  Re-read plan"), ("reread", "5  Gentle re-reads"), ("export", "6  Export")]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def heading(text):
    l = QLabel(text)
    f = l.font()
    f.setPointSizeF(f.pointSizeF() * 1.25)
    f.setBold(True)
    l.setFont(f)
    return l


def para(text):
    l = QLabel(text)
    l.setWordWrap(True)
    l.setTextFormat(Qt.RichText)
    return l


class MainWindow(QMainWindow):
    def __init__(self, port, engine_proc=None, sim=True):
        super().__init__()
        self.engine_proc = engine_proc
        self.busy = False
        self.summary = {}
        self.map_pending = False
        self.setWindowTitle("QIC tape recovery" + (" - SIMULATED DRIVE" if sim else ""))
        self.resize(1280, 780)

        self.conn = EngineConnection(port, self)
        self.conn.event.connect(self.on_event)
        self.conn.connected.connect(self.on_connected)
        self.conn.disconnected.connect(lambda: self.set_conn_status(False))

        # ---- top bar
        top = QHBoxLayout()
        self.title = QLabel("<b>QIC tape recovery</b>" + ("  <span style='color:#BA7517'>simulated drive</span>"
                                                           if sim else ""))
        self.status_lbl = QLabel("connecting to engine...")
        self.rest_bar = QProgressBar()
        self.rest_bar.setMaximumWidth(220)
        self.rest_bar.setFormat("resting %vs")
        self.rest_bar.hide()
        self.stop_btn = QPushButton("STOP TAPE")
        self.stop_btn.setMinimumSize(150, 44)
        self.stop_btn.setStyleSheet("QPushButton{background:#A32D2D;color:white;font-weight:bold;border-radius:6px}"
                                    "QPushButton:pressed{background:#791F1F}")
        self.stop_btn.clicked.connect(lambda: self.conn.call("stop"))
        top.addWidget(self.title)
        top.addStretch(1)
        top.addWidget(self.status_lbl)
        top.addWidget(self.rest_bar)
        top.addWidget(self.stop_btn)

        # ---- left: steps
        self.steps = QListWidget()
        self.steps.setMaximumWidth(170)
        for key, label in STEPS:
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, key)
            self.steps.addItem(it)
        self.steps.currentRowChanged.connect(self.show_step)

        # ---- centre: map + step pages
        self.map = TapeMap()
        self.map.regionSelected.connect(self.show_region)
        map_scroll = self.map
        self.pages = QStackedWidget()
        self.pages.addWidget(self.page_setup())
        self.pages.addWidget(self.page_survey())
        self.pages.addWidget(self.page_map())
        self.pages.addWidget(self.page_plan())
        self.pages.addWidget(self.page_reread())
        self.pages.addWidget(self.page_export())

        centre = QSplitter(Qt.Vertical)
        centre.addWidget(map_scroll)
        centre.addWidget(self.pages)
        centre.setSizes([480, 250])
        centre.setStretchFactor(0, 1)

        # ---- right: details
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.addWidget(heading("Cartridge"))
        self.cart_lbl = para("-")
        rl.addWidget(self.cart_lbl)
        rl.addWidget(heading("Blocks"))
        self.counts_lbl = para("-")
        rl.addWidget(self.counts_lbl)
        rl.addWidget(heading("Selected region"))
        self.region_lbl = para("Click a region outline on the map.")
        rl.addWidget(self.region_lbl)
        rl.addStretch(1)
        right.setMaximumWidth(280)

        # ---- bottom: log
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(3000)
        self.logbox.setFont(QFont("monospace", 9))

        mid = QSplitter(Qt.Horizontal)
        mid.addWidget(self.steps)
        mid.addWidget(centre)
        mid.addWidget(right)
        mid.setStretchFactor(1, 1)
        outer = QSplitter(Qt.Vertical)
        outer.addWidget(mid)
        outer.addWidget(self.logbox)
        outer.setSizes([640, 140])

        root = QWidget()
        lay = QVBoxLayout(root)
        lay.addLayout(top)
        lay.addWidget(outer, 1)
        self.setCentralWidget(root)
        self.steps.setCurrentRow(0)

        self.map_timer = QTimer(self)
        self.map_timer.setInterval(700)
        self.map_timer.timeout.connect(self.refresh_map_if_busy)
        self.map_timer.start()
        self.conn.connect_to_engine()

    # ------------------------------------------------------------------ pages
    def _page(self, title, text, *widgets):
        w = QWidget()
        l = QVBoxLayout(w)
        l.addWidget(heading(title))
        l.addWidget(para(text))
        for x in widgets:
            if isinstance(x, QWidget):
                l.addWidget(x)
            else:
                l.addLayout(x)
        l.addStretch(1)
        return w

    def _btn(self, text, slot, primary=True):
        b = QPushButton(text)
        b.setMinimumHeight(34)
        if primary:
            b.setStyleSheet("QPushButton{font-weight:bold}")
        b.clicked.connect(slot)
        row = QHBoxLayout()
        row.addWidget(b)
        row.addStretch(1)
        b._row = row
        return b

    def page_setup(self):
        self.wp_check = QCheckBox("The cartridge's SAFE / write-protect switch is set")
        self.setup_btn = self._btn("Open drive and prime", self.do_setup)
        return self._page("Setup",
                          "Insert the cartridge with its write-protect switch set to <b>SAFE</b>. Setup opens the "
                          "drive, identifies the cartridge, and does the one-block prime read that sets the read "
                          "speed and read channel. Nothing else moves the tape until you start the survey.",
                          self.wp_check, self.setup_btn._row)

    def page_survey(self):
        self.survey_btn = self._btn("Start survey pass", lambda: self.run_action("survey"))
        self.survey_lbl = para("")
        return self._page("Survey pass",
                          "One continuous pass along each track in its own direction, with the flux capture "
                          "running the whole time. The drive's own retries are never used, so there is no "
                          "back-and-forth over bad spots. The survey stops at the first track with no data.<br>"
                          "Watch the map fill in. STOP halts the tape at once; Start resumes with the next "
                          "unfinished track.", self.survey_btn._row, self.survey_lbl)

    def page_map(self):
        self.map_text = para("Run the survey first.")
        return self._page("Damage map",
                          "Red blocks failed every read so far. Blue blocks were recovered, either on a later read "
                          "or by combining several damaged reads. Blocks that are bad near the same position on "
                          "several tracks usually mean physical damage, such as the brake-band zone near the "
                          "start of the tape.", self.map_text)

    def page_plan(self):
        self.budget = QSpinBox()
        self.budget.setRange(1, 10)
        self.budget.setValue(3)
        self.rest = QSpinBox()
        self.rest.setRange(5, 600)
        self.rest.setValue(20)
        self.rest.setSuffix(" s")
        self.rev_rest = QSpinBox()
        self.rev_rest.setRange(5, 600)
        self.rev_rest.setValue(30)
        self.rev_rest.setSuffix(" s")
        form = QFormLayout()
        form.addRow("Extra passes per region (wear budget)", self.budget)
        form.addRow("Rest between motions", self.rest)
        form.addRow("Rest before reversing", self.rev_rest)
        box = QGroupBox("Gentleness")
        box.setLayout(form)
        self.plan_btn = self._btn("Make plan", self.do_plan)
        self.plan_text = para("")
        return self._page("Re-read plan",
                          "Each damaged region gets a few extra passes, alternating direction. Every pass starts "
                          "from a run-up outside the region and carries on past it, so the tape is never stopped "
                          "or reversed on a bad spot, and never turned around near either end of the reel.",
                          box, self.plan_btn._row, self.plan_text)

    def page_reread(self):
        self.reread_btn = self._btn("Run plan", lambda: self.run_action("run_plan"))
        self.reread_lbl = para("")
        return self._page("Gentle re-reads",
                          "The engine works through the plan, resting between motions. A region is skipped "
                          "once all its blocks are recovered or its wear budget is used up. STOP is always safe; "
                          "Run plan resumes where it left off.", self.reread_btn._row, self.reread_lbl)

    def page_export(self):
        self.export_btn = self._btn("Write report", lambda: self.run_action("export"))
        self.export_lbl = para("")
        return self._page("Export",
                          "Writes the recovery report into the project folder. Writing the .tap image from the "
                          "real captures uses the qicflux decoder (see docs/RECOVERY_APP.md).",
                          self.export_btn._row, self.export_lbl)

    def show_step(self, row):
        self.pages.setCurrentIndex(max(0, row))

    # ------------------------------------------------------------------ actions
    def do_setup(self):
        if not self.wp_check.isChecked():
            QMessageBox.warning(self, "Write-protect", "Set the cartridge to SAFE and tick the box first.")
            return
        self.run_action("setup", write_protected=True)

    def do_plan(self):
        self.conn.call("settings", min_rest_s=self.rest.value(), reverse_rest_s=self.rev_rest.value(),
                       wear_budget=self.budget.value())
        self.run_action("make_plan", budget=self.budget.value())

    def run_action(self, cmd, **args):
        if self.busy:
            return
        self.set_busy(True)
        self.conn.call(cmd, callback=lambda ev, cmd=cmd: self.on_action_done(cmd, ev), **args)

    def on_action_done(self, cmd, ev):
        self.set_busy(False)
        if not ev.get("ok"):
            err = ev.get("error", "?")
            if err != "stopped":
                QMessageBox.warning(self, cmd, err)
        res = ev.get("result") or {}
        if cmd == "setup" and ev.get("ok"):
            c = res["cartridge"]
            self.cart_lbl.setText(f"{c['format']}<br>{c['tracks']} tracks<br>"
                                  f"{c['blocks_per_track']:,} blocks per track (max)")
            self.steps.setCurrentRow(1)
        elif cmd == "survey" and ev.get("ok"):
            self.steps.setCurrentRow(2)
        elif cmd == "make_plan" and ev.get("ok"):
            regions = len({s["region"] for s in res})
            self.plan_text.setText(f"<b>{len(res)}</b> re-read passes over <b>{regions}</b> regions.")
        elif cmd == "export" and ev.get("ok"):
            self.export_lbl.setText(f"Report: <code>{res['report']}</code>")
        self.request_map()

    def set_busy(self, b):
        self.busy = b
        for btn in (self.setup_btn, self.survey_btn, self.plan_btn, self.reread_btn, self.export_btn):
            btn.setEnabled(not b)

    # ------------------------------------------------------------------ engine events
    def on_connected(self):
        self.set_conn_status(True)
        self.conn.call("status", callback=self.on_status)
        self.request_map()

    def on_status(self, ev):
        r = ev.get("result", {})
        self.set_busy(r.get("busy", False))
        s = r.get("settings", {})
        if s:
            self.budget.setValue(int(s.get("wear_budget", 3)))
            self.rest.setValue(int(s.get("min_rest_s", 20)))
            self.rev_rest.setValue(int(s.get("reverse_rest_s", 30)))

    def set_conn_status(self, ok):
        self.status_lbl.setText("engine connected" if ok else "<span style='color:#A32D2D'>engine "
                                                              "disconnected</span>")

    def request_map(self):
        if self.map_pending or not self.conn.is_connected():
            return
        self.map_pending = True
        self.conn.call("map", callback=self.on_map)

    def refresh_map_if_busy(self):
        if self.busy:
            self.request_map()

    def on_map(self, ev):
        self.map_pending = False
        data = ev.get("result")
        if not data or not data.get("cartridge"):
            return
        self.map.set_data(data)
        c = data["cartridge"]
        self.cart_lbl.setText(f"{c['format']}<br>{c['tracks']} tracks<br>"
                              f"{c['blocks_per_track']:,} blocks per track (max)")
        self.update_summary(data["summary"])
        regions = data["regions"]
        if regions:
            worst = sorted(regions, key=lambda r: -r["unrecovered"])[:6]
            rows = "".join(f"<tr><td>{r['id']}</td><td>{r['track']}</td><td>{r['first_addr']}-{r['last_addr']}"
                           f"</td><td>{r['unrecovered']}/{r['blocks']}</td><td>{r['passes']}</td></tr>"
                           for r in worst)
            self.map_text.setText(f"<b>{len(regions)}</b> damaged regions. Largest:<table cellspacing=6>"
                                  "<tr><th>Region</th><th>Track</th><th>Blocks</th><th>Bad</th><th>Passes</th></tr>"
                                  f"{rows}</table>")
        plan = data.get("plan") or []
        if plan:
            done = sum(1 for s in plan if s["status"] != "pending")
            self.reread_lbl.setText(f"Plan progress: {done} of {len(plan)} steps.")

    def update_summary(self, s):
        self.summary = s
        b = s.get("blocks", {})
        total = sum(v for k, v in b.items() if k != "blank")
        self.counts_lbl.setText(
            f"<span style='color:#3B6D11'>■</span> good {b.get('good', 0):,}<br>"
            f"<span style='color:#185FA5'>■</span> recovered {b.get('recovered', 0):,}<br>"
            f"<span style='color:#A32D2D'>■</span> bad {b.get('bad', 0):,}<br>"
            f"total read {total:,}<br>passes {s.get('passes', 0)}")

    def show_region(self, r):
        self.region_lbl.setText(f"Region {r['id']}, track {r['track']}<br>blocks {r['first_addr']}-"
                                f"{r['last_addr']} ({r['blocks']})<br>still bad: <b>{r['unrecovered']}</b><br>"
                                f"passes so far: {r['passes']} (budget {r['budget']})<br>"
                                f"position {r['start']:.0f}-{r['end']:.0f}")

    def on_event(self, ev):
        e = ev.get("event")
        if e == "log":
            self.log(ev["msg"], ev.get("level", "info"))
        elif e == "head":
            self.map.set_head(ev["track"], ev["pos"], ev.get("direction"))
        elif e == "rest":
            left = ev.get("seconds_left", 0)
            if left > 0:
                self.rest_bar.setMaximum(int(ev.get("of", left)) or 1)
                self.rest_bar.setValue(int(left))
                self.rest_bar.show()
            else:
                self.rest_bar.hide()
        elif e == "state":
            act = ev.get("action")
            self.status_lbl.setText(ev["state"] + (f": {act}" if act else ""))
        elif e in ("pass", "map", "idle"):
            if "summary" in ev:
                self.update_summary(ev["summary"])
            self.request_map()
        elif e == "motion" and ev.get("what") == "stop":
            self.log(f"tape stopped at {ev['pos']:.0f} ({ev['why']})")

    def log(self, msg, level="info"):
        color = {"error": "#A32D2D", "warn": "#854F0B"}.get(level)
        stamp = time.strftime("%H:%M:%S")
        if color:
            self.logbox.appendHtml(f"<span style='color:{color}'>{stamp}  {msg}</span>")
        else:
            self.logbox.appendPlainText(f"{stamp}  {msg}")
        self.logbox.moveCursor(QTextCursor.End)

    def closeEvent(self, ev):
        if self.busy and QMessageBox.question(self, "Quit", "The engine is working. Stop the tape and quit?") \
                != QMessageBox.Yes:
            ev.ignore()
            return
        self.conn.call("stop")
        self.conn.call("shutdown")
        self.conn.sock.flush()
        self.conn.sock.waitForBytesWritten(500)
        if self.engine_proc:
            try:
                self.engine_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.engine_proc.terminate()
        ev.accept()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sim", action="store_true")
    g.add_argument("--real", action="store_true")
    g.add_argument("--connect", type=int, metavar="PORT", help="attach to a running engine")
    ap.add_argument("--project", default=os.path.expanduser("~/qic-projects/" + time.strftime("%Y%m%d-%H%M%S")))
    ap.add_argument("--serial", default="/dev/ttyUSB0")
    ap.add_argument("--speedup", default="40")
    ap.add_argument("--blocks-per-track", default="6000")
    ap.add_argument("--screenshot", help=argparse.SUPPRESS)
    a, qt_args = ap.parse_known_args(argv)

    app = QApplication([sys.argv[0]] + qt_args)
    proc = None
    if a.connect:
        port = a.connect
    else:
        port = free_port()
        cmd = [sys.executable, "-m", "qicrecover.server", "--project", a.project, "--port", str(port)]
        cmd += (["--sim", "--speedup", a.speedup, "--blocks-per-track", a.blocks_per_track] if a.sim
                else ["--real", "--serial", a.serial])
        proc = subprocess.Popen(cmd, cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    w = MainWindow(port, proc, sim=not a.real)
    w.show()
    if a.screenshot:
        from .shot import drive_screenshot
        drive_screenshot(w, a.screenshot)
    rc = app.exec()
    if proc and proc.poll() is None:
        proc.terminate()
    return rc


if __name__ == "__main__":
    sys.exit(main())
