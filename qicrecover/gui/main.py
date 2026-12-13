"""qicrecover GUI - a step-by-step wizard for recovering a QIC cartridge.

    python -m qicrecover.gui --sim [--project DIR]                 # simulated drive, no hardware
    python -m qicrecover.gui --real --serial /dev/ttyUSB0 --project DIR   # experimental
    python -m qicrecover.gui --connect 47401                       # attach to an engine already running

The GUI never moves the tape itself: it sends requests to the engine process, which owns every safety rule.
Closing the window, or the GUI crashing, stops the tape (the engine stops on disconnect).
"""
from __future__ import annotations

import argparse
import html
import os
import socket
import subprocess
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (QApplication, QCheckBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
                               QPushButton, QSpinBox, QSplitter, QStackedWidget, QToolTip, QVBoxLayout,
                               QWidget)

from .activity import ActivityPanel, ManualPanel
from .conn import EngineConnection
from .tapemap import TapeMap

STEPS = ["Setup", "Survey pass", "Damage map", "Re-read plan", "Gentle re-reads", "Export"]
SETUP, SURVEY, MAP, PLAN, REREAD, EXPORT = range(6)
PRIMARY = ("QPushButton{background:#185FA5;color:white;font-weight:bold;border-radius:5px;padding:6px 18px}"
           "QPushButton:disabled{background:#5F5E5A;color:#B4B2A9}")
PLAIN = "QPushButton{padding:6px 18px}"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def para(text=""):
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
        self.current = SETUP
        self.reached_plan = False
        self.exported = False
        self.setWindowTitle("QIC tape recovery" + (" - SIMULATED DRIVE" if sim else ""))
        self.resize(1400, 900)

        self.conn = EngineConnection(port, self)
        self.conn.event.connect(self.on_event)
        self.conn.connected.connect(self.on_connected)
        self.conn.disconnected.connect(lambda: self.status_lbl.setText(
            "<span style='color:#E24B4A'>engine disconnected</span>"))

        # ---- top bar
        top = QHBoxLayout()
        top.addWidget(QLabel("<b>QIC tape recovery</b>" + ("  <span style='color:#BA7517'>simulated drive</span>"
                                                            if sim else "")))
        top.addStretch(1)
        self.status_lbl = QLabel("connecting to engine...")
        top.addWidget(self.status_lbl)
        self.stop_btn = QPushButton("STOP TAPE")
        self.stop_btn.setMinimumSize(150, 44)
        self.stop_btn.setStyleSheet("QPushButton{background:#A32D2D;color:white;font-weight:bold;border-radius:6px}"
                                    "QPushButton:pressed{background:#791F1F}")
        self.stop_btn.clicked.connect(lambda: self.conn.call("stop"))
        top.addWidget(self.stop_btn)

        # ---- left: wizard steps
        self.steps = QListWidget()
        self.steps.setMaximumWidth(220)
        self.steps.setMinimumWidth(190)
        f = self.steps.font()
        f.setPointSizeF(f.pointSizeF() * 1.1)
        self.steps.setFont(f)
        self.steps.setSpacing(3)
        for i, name in enumerate(STEPS):
            self.steps.addItem(QListWidgetItem(f"{i + 1}  {name}"))
        self.steps.itemClicked.connect(lambda it: self.go(self.steps.row(it)))

        # ---- centre: map on top; wizard page + activity panel below
        self.map = TapeMap()
        self.map.regionSelected.connect(self.show_region)
        self.map.hoverBlocks.connect(self.on_hover_blocks)
        self.hover_req = None
        self.hover_timer = QTimer(self)
        self.hover_timer.setSingleShot(True)
        self.hover_timer.setInterval(90)
        self.hover_timer.timeout.connect(self.fetch_hover)
        self.pages = QStackedWidget()
        for build in (self.page_setup, self.page_survey, self.page_map, self.page_plan, self.page_reread,
                      self.page_export):
            self.pages.addWidget(build())
        wizard = QWidget()
        wl = QVBoxLayout(wizard)
        wl.setContentsMargins(4, 4, 4, 4)
        self.step_title = QLabel()
        ft = self.step_title.font()
        ft.setPointSizeF(ft.pointSizeF() * 1.45)
        ft.setBold(True)
        self.step_title.setFont(ft)
        wl.addWidget(self.step_title)
        wl.addWidget(self.pages, 1)
        nav = QHBoxLayout()
        self.back_btn = QPushButton("← Back")
        self.back_btn.setStyleSheet(PLAIN)
        self.back_btn.clicked.connect(lambda: self.go(self.current - 1))
        self.next_btn = QPushButton("Next →")
        self.next_btn.clicked.connect(self.on_next)
        nav.addWidget(self.back_btn)
        nav.addStretch(1)
        nav.addWidget(self.next_btn)
        wl.addLayout(nav)

        self.activity = ActivityPanel()
        self.manual = ManualPanel(self.conn, self.run_action)
        act_col = QWidget()
        acl = QVBoxLayout(act_col)
        acl.setContentsMargins(0, 0, 0, 0)
        acl.addWidget(self.activity, 1)
        acl.addWidget(self.manual)
        lower = QSplitter(Qt.Horizontal)
        lower.addWidget(wizard)
        lower.addWidget(act_col)
        lower.setSizes([560, 700])
        centre = QSplitter(Qt.Vertical)
        centre.addWidget(self.map)
        centre.addWidget(lower)
        centre.setSizes([420, 420])

        # ---- right: details
        right = QWidget()
        rl = QVBoxLayout(right)
        for title, attr in (("Cartridge", "cart_lbl"), ("Blocks", "counts_lbl"), ("Selected region", "region_lbl")):
            rl.addWidget(QLabel(f"<b>{title}</b>"))
            lbl = para("-")
            setattr(self, attr, lbl)
            rl.addWidget(lbl)
            rl.addSpacing(8)
        self.region_lbl.setText("Click a region outline on the map.")
        rl.addStretch(1)
        right.setMaximumWidth(260)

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
        outer.setSizes([780, 110])

        root = QWidget()
        lay = QVBoxLayout(root)
        lay.addLayout(top)
        lay.addWidget(outer, 1)
        self.setCentralWidget(root)

        self.map_timer = QTimer(self)
        self.map_timer.setInterval(700)
        self.map_timer.timeout.connect(lambda: self.busy and self.request_map())
        self.map_timer.start()
        self.update_wizard()
        self.conn.connect_to_engine()

    # ------------------------------------------------------------------ pages
    def _page(self, intro, *items):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(para(intro))
        for x in items:
            (l.addWidget if isinstance(x, QWidget) else l.addLayout)(x)
        l.addStretch(1)
        return w

    def _action(self, text, slot):
        b = QPushButton(text)
        b.setStyleSheet(PRIMARY)
        b.setMinimumHeight(36)
        b.clicked.connect(slot)
        row = QHBoxLayout()
        row.addWidget(b)
        row.addStretch(1)
        return b, row

    def page_setup(self):
        self.wp_check = QCheckBox("The cartridge's write-protect switch is set to SAFE")
        self.setup_btn, row = self._action("Open drive and prime", self.do_setup)
        self.setup_result = para()
        return self._page("Insert the cartridge with its write-protect switch set to <b>SAFE</b>. Setup opens the "
                          "drive, identifies the cartridge and does the one-block prime read that sets the read "
                          "speed and read channel. Nothing else moves the tape until you start the survey.",
                          self.wp_check, row, self.setup_result)

    def page_survey(self):
        self.survey_btn, row = self._action("Start survey pass", lambda: self.run_action("survey"))
        self.survey_result = para()
        return self._page("One continuous pass along each track in its own direction, with the flux capture "
                          "running the whole time. The drive's own retries are never used, so there is no "
                          "back-and-forth over bad spots. The survey ends at the first track with no data.<br><br>"
                          "STOP halts the tape at once; pressing the button again resumes with the next unfinished "
                          "track.", row, self.survey_result)

    def page_map(self):
        self.map_text = para("Run the survey first.")
        return self._page("Red blocks failed every read so far. Blue blocks were recovered, either on a later "
                          "read or by combining several damaged reads. Damage at the same position on several "
                          "tracks usually means physical damage, such as the brake-band zone near the start of "
                          "the tape. Click a region outline for its details.", self.map_text)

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
        self.vary_off = QCheckBox("Vary the head position on later attempts (centre, +1, -1, +2, -2 steps)")
        self.vary_off.setChecked(True)
        self.vary_note = QLabel("")
        self.vary_note.setWordWrap(True)
        form.addRow(self.vary_off)
        form.addRow(self.vary_note)
        box = QGroupBox("How gentle")
        box.setLayout(form)
        self.plan_btn, row = self._action("Make plan", self.do_plan)
        self.plan_text = para()
        return self._page("Each damaged region gets a few extra passes, alternating direction and, if the drive "
                          "can, moving the head slightly off the track centre on later attempts. Every pass "
                          "starts from a run-up before the region and carries on past it, so the tape is never "
                          "stopped or reversed on a bad spot, and never turned around near either end of the reel.",
                          box, row, self.plan_text)

    def page_reread(self):
        self.reread_btn, row = self._action("Run plan", lambda: self.run_action("run_plan"))
        self.reread_lbl = para()
        return self._page("The engine works through the plan, resting between motions. The activity panel shows "
                          "each attempt and, as soon as its capture is decoded, the result for every damaged "
                          "block. A region is skipped once all its blocks are recovered or its wear budget is "
                          "used. STOP is always safe; Run plan resumes where it left off.", row, self.reread_lbl)

    def page_export(self):
        self.export_btn, row = self._action("Write report", lambda: self.run_action("export"))
        self.export_lbl = para()
        return self._page("Writes the recovery report into the project folder. Writing the .tap image from the "
                          "real captures uses the qicflux decoder (see docs/RECOVERY_APP.md).",
                          row, self.export_lbl)

    # ------------------------------------------------------------------ wizard state
    def done(self, i):
        s = self.summary
        nothing_bad = bool(s.get("survey_complete")) and s.get("regions", 0) == 0
        return [bool(s.get("has_cartridge")),
                bool(s.get("survey_complete")),
                bool(s.get("survey_complete")) and self.reached_plan,
                s.get("plan_total", 0) > 0 or nothing_bad,
                (s.get("plan_total", 0) > 0 and s.get("plan_pending", 1) == 0) or nothing_bad,
                self.exported][i]

    def furthest(self):
        i = 0
        while i < EXPORT and self.done(i):
            i += 1
        return i

    def go(self, i):
        allowed = max(self.furthest(), self.current, MAP if self.done(SURVEY) else 0)
        if self.current == MAP and i == PLAN and self.done(SURVEY):
            allowed = PLAN
        if self.busy or i < 0 or i > allowed:
            self.update_wizard()
            return
        self.current = i
        if i >= PLAN:
            self.reached_plan = True
        self.update_wizard()

    def on_next(self):
        if self.current == REREAD and not self.done(REREAD):
            if QMessageBox.question(self, "Skip re-reads", f"{self.summary.get('plan_pending', 0)} planned passes "
                                    "have not run yet. Skip them and go to Export?") != QMessageBox.Yes:
                return
            self.current = EXPORT
            self.update_wizard()
            return
        self.go(self.current + 1)

    def update_wizard(self):
        far = max(self.furthest(), self.current)
        for i in range(len(STEPS)):
            it = self.steps.item(i)
            mark = "▶" if i == self.current else "✓" if self.done(i) else "  "
            it.setText(f"{mark}  {i + 1}  {STEPS[i]}")
            enabled = i == self.current or (i <= far and not self.busy)
            it.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled if enabled else Qt.NoItemFlags)
            fnt = it.font()
            fnt.setBold(i == self.current)
            it.setFont(fnt)
        self.steps.setCurrentRow(self.current)
        self.pages.setCurrentIndex(self.current)
        self.step_title.setText(f"Step {self.current + 1} of {len(STEPS)}: {STEPS[self.current]}")
        self.back_btn.setEnabled(self.current > 0 and not self.busy)
        self.next_btn.setVisible(self.current != EXPORT)
        ready = self.done(self.current) or (self.current == MAP and self.done(SURVEY))
        skip = self.current == REREAD and not ready and self.summary.get("plan_total", 0) > 0
        self.next_btn.setText("Skip remaining re-reads →" if skip else "Next →")
        self.next_btn.setEnabled(not self.busy and bool(ready or skip))
        self.next_btn.setStyleSheet(PRIMARY if ready else PLAIN)
        for b in (self.setup_btn, self.survey_btn, self.plan_btn, self.reread_btn, self.export_btn):
            b.setEnabled(not self.busy)
        self.survey_btn.setText("Continue survey" if self.summary.get("tracks_done") and
                                not self.summary.get("survey_complete") else "Start survey pass")

    # ------------------------------------------------------------------ actions
    def do_setup(self):
        if not self.wp_check.isChecked():
            QMessageBox.warning(self, "Write-protect", "Set the cartridge to SAFE and tick the box first.")
            return
        self.run_action("setup", write_protected=True)

    def do_plan(self):
        self.conn.call("settings", min_rest_s=self.rest.value(), reverse_rest_s=self.rev_rest.value(),
                       wear_budget=self.budget.value(), vary_head_offset=self.vary_off.isChecked())
        self.run_action("make_plan", budget=self.budget.value())

    def run_action(self, cmd, **args):
        if self.busy:
            return
        self.busy = True
        self.update_wizard()
        self.manual.update_state(busy=True)
        self.conn.call(cmd, callback=lambda ev, cmd=cmd: self.on_action_done(cmd, ev), **args)

    def on_action_done(self, cmd, ev):
        self.busy = False
        self.manual.update_state(busy=False)
        ok = ev.get("ok")
        if ok and cmd == "retry":
            cmd = "survey" if self.current <= SURVEY else "run_plan"
        if not ok and ev.get("error") != "stopped":
            QMessageBox.warning(self, cmd, ev.get("error", "?"))
        res = ev.get("result") or {}
        if ok and cmd == "setup":
            self.show_cartridge(res["cartridge"])
            self.setup_result.setText("✓ Drive ready and cartridge identified. Click <b>Next</b>.")
        elif ok and cmd == "survey":
            b = res.get("blocks", {})
            self.survey_result.setText(
                f"✓ Survey finished: {b.get('good', 0):,} good, {b.get('recovered', 0):,} recovered, "
                f"<b>{b.get('bad', 0):,} bad</b> blocks in {res.get('regions', 0)} damaged regions. "
                "Click <b>Next</b> to review the map." if res.get("survey_complete") else "Survey paused.")
        elif ok and cmd == "make_plan":
            regions = len({s["region"] for s in res})
            offs = sorted({s.get("offset", 0) for s in res})
            self.plan_text.setText(f"✓ <b>{len(res)}</b> re-read passes over <b>{regions}</b> regions" +
                                   (f", head offsets {', '.join(f'{o:+d}' for o in offs)}" if len(offs) > 1 else "")
                                   + ". Click <b>Next</b> to run them." if res else "✓ Nothing to re-read.")
        elif ok and cmd == "run_plan":
            b = res.get("blocks", {})
            self.reread_lbl.setText(f"✓ Recovered {b.get('recovered', 0):,} blocks; still bad: "
                                    f"<b>{b.get('bad', 0):,}</b>." + (" Click <b>Next</b> to export."
                                                                       if not res.get("plan_pending") else ""))
        elif ok and cmd == "export":
            self.exported = True
            self.export_lbl.setText(f"✓ Report written: <code>{html.escape(res['report'])}</code>")
        if "blocks" in res:
            self.update_summary(res)
        self.conn.call("status", callback=self.on_status)
        self.request_map()

    # ------------------------------------------------------------------ engine events
    def on_connected(self):
        self.status_lbl.setText("engine connected")
        self.conn.call("status", callback=lambda ev: self.on_status(ev, first=True))
        self.conn.call("activity", callback=lambda ev: ev.get("result") and self.activity.on_activity(ev["result"]))
        self.request_map()

    def on_status(self, ev, first=False):
        r = ev.get("result", {})
        self.busy = r.get("busy", False)
        s = r.get("settings", {})
        if s and first:
            self.budget.setValue(int(s.get("wear_budget", 3)))
            self.rest.setValue(int(s.get("min_rest_s", 20)))
            self.rev_rest.setValue(int(s.get("reverse_rest_s", 30)))
            self.vary_off.setChecked(bool(s.get("vary_head_offset", True)))
        self.update_summary(r.get("summary", {}))
        if first:
            if self.summary.get("plan_total"):
                self.reached_plan = True
            self.current = self.furthest()
        self.update_wizard()

    def request_map(self):
        if self.map_pending or not self.conn.is_connected():
            return
        self.map_pending = True
        self.conn.call("map", callback=self.on_map)

    def on_map(self, ev):
        self.map_pending = False
        data = ev.get("result")
        if not data or not data.get("cartridge"):
            return
        self.map.set_data(data)
        self.show_cartridge(data["cartridge"])
        self.update_summary(data["summary"])
        regions = data["regions"]
        if regions:
            worst = sorted(regions, key=lambda r: -r["unrecovered"])[:8]
            rows = "".join(f"<tr><td>{r['id']}</td><td>{r['track']}</td><td>{r['first_addr']:,}-"
                           f"{r['last_addr']:,}</td><td>{r['unrecovered']}/{r['blocks']}</td><td>{r.get('wear', 0)}</td>"
                           "</tr>" for r in worst)
            self.map_text.setText(f"<b>{len(regions)}</b> damaged regions. Worst first:<table cellspacing=6>"
                                  "<tr><th align=left>Region</th><th align=left>Track</th><th align=left>Blocks</th>"
                                  "<th align=left>Bad</th><th align=left>Passed over</th></tr>" + rows + "</table>")
        elif self.summary.get("survey_complete"):
            self.map_text.setText("✓ No damaged blocks - nothing to re-read.")

    def show_cartridge(self, c):
        self.cart_lbl.setText(f"{c['format']}<br>{c['tracks']} tracks<br>"
                              f"{c['blocks_per_track']:,} blocks per track (max)")

    def update_summary(self, s):
        if not s:
            return
        self.summary = s
        b = s.get("blocks", {})
        total = sum(v for k, v in b.items() if k != "blank")
        self.counts_lbl.setText(
            f"<span style='color:#97C459'>■</span> good {b.get('good', 0):,}<br>"
            f"<span style='color:#378ADD'>■</span> recovered {b.get('recovered', 0):,}<br>"
            f"<span style='color:#E24B4A'>■</span> bad {b.get('bad', 0):,}<br>"
            f"total read {total:,}<br>passes {s.get('passes', 0)}")
        caps = s.get("capabilities") or {}
        n = int(caps.get("head_offset_steps", 0))
        self.vary_off.setEnabled(n > 0)
        self.vary_note.setText(f"This drive can offset the head up to ±{n} steps." if n else
                               "Head offset is not available on this drive yet, so attempts vary only direction.")
        self.manual.update_state(summary=s)
        if not self.busy:
            self.update_wizard()

    def show_region(self, r):
        self.region_lbl.setText(f"Region {r['id']}, track {r['track']}<br>blocks {r['first_addr']:,}-"
                                f"{r['last_addr']:,} ({r['blocks']})<br>still bad: <b>{r['unrecovered']}</b><br>"
                                f"re-read attempts: {r['passes']} of {r['budget']}<br>"
                                f"tape has passed over it {r.get('wear', 0)} times")

    def on_event(self, ev):
        e = ev.get("event")
        if e == "log":
            self.log(ev["msg"], ev.get("level", "info"))
        elif e == "activity":
            self.activity.on_activity(ev)
        elif e == "head":
            self.map.set_head(ev["track"], ev["pos"], ev.get("direction"))
            self.activity.on_head(ev)
            self.manual.set_position(ev["pos"])
        elif e == "detail":
            self.activity.on_detail(ev["text"])
        elif e == "rest":
            self.activity.on_rest(ev)
        elif e == "results":
            self.activity.on_results(ev["items"])
        elif e == "state":
            act = ev.get("action")
            self.status_lbl.setText(ev["state"] + (f": {act}" if act else ""))
        elif e in ("pass", "map", "idle"):
            if "summary" in ev:
                self.update_summary(ev["summary"])
            self.request_map()

    # ------------------------------------------------------------------ map hover: block history
    def on_hover_blocks(self, track, a0, a1, gpos):
        self.hover_req = (track, a0, a1, gpos)
        self.hover_timer.start()

    def fetch_hover(self):
        if not self.hover_req or not self.conn.is_connected():
            return
        track, a0, a1, gpos = self.hover_req
        self.conn.call("block_info", callback=lambda ev, key=self.hover_req: self.show_hover(ev, key),
                       track=track, addr=a0, addr_to=a1)

    def show_hover(self, ev, key):
        if key != self.hover_req or not ev.get("ok"):
            return
        i = ev["result"]
        a0, a1 = i["range"]
        state = i["state"]
        col = {"good": "#97C459", "recovered": "#378ADD", "bad": "#E24B4A"}.get(state, "#B4B2A9")
        lines = [f"<b>Track {i['track']} · block {i['addr']:,}</b>"]
        if a1 > a0:
            rc = i["range_counts"]
            lines.append(f"<small>this pixel covers blocks {a0:,}-{a1:,}: " +
                         ", ".join(f"{v} {k}" for k, v in rc.items()) + " (showing the worst)</small>")
        how = {"multipass": "combined damaged reads", "dpll-retry": "tracking-PLL retry",
               "flux": "clean read"}.get(i.get("src"), i.get("src") or "")
        st = f"<span style='color:{col}'><b>{state.upper()}</b></span>"
        if state == "bad":
            st += f" - {i['missing']} of {i['total']} bytes still failing"
        elif state == "recovered":
            st += f" ({how})"
        lines.append(st)
        r = self.map.region_for(i["track"], i["addr"])
        if r:
            lines.append(f"Region {r['id']}: {r['unrecovered']} of {r['blocks']} still bad, re-read attempts "
                         f"{r['passes']} of {r['budget']}, passed over {r.get('wear', 0)} times")
        reads = i["reads"]
        if reads:
            rows = []
            for rd in reads[-10:]:
                res = ("<span style='color:#639922'>✔ ok</span>" + (f" ({rd['source']})" if rd["source"] != "flux"
                                                                     else "") if rd["ok"] else
                       f"<span style='color:#E24B4A'>✖ {rd['bad']} bytes bad</span>")
                off = f"{rd['offset']:+d}" if rd["offset"] else ""
                rows.append(f"<tr><td>pass {rd['pass']}</td><td>{rd['kind']}</td><td>{rd['direction']}</td>"
                            f"<td>{off}</td><td>{res}</td></tr>")
            more = f"<br><small>... {len(reads) - 10} earlier reads not shown</small>" if len(reads) > 10 else ""
            lines.append(f"Read {len(reads)} time{'s' if len(reads) != 1 else ''} "
                         f"({sum(1 for r in reads if not r['ok'])} failed):"
                         "<table cellspacing=4><tr><th align=left>Pass</th><th align=left>Kind</th>"
                         "<th align=left>Direction</th><th align=left>Offset</th><th align=left>Result</th></tr>"
                         + "".join(rows) + "</table>" + more)
        else:
            lines.append("Not read yet")
        QToolTip.showText(key[3], "<br>".join(lines), self.map)

    def log(self, msg, level="info"):
        color = {"error": "#E24B4A", "warn": "#EF9F27"}.get(level, self.palette().text().color().name())
        self.logbox.appendHtml(f"<span style='color:{color}'>{time.strftime('%H:%M:%S')}  "
                               f"{html.escape(msg)}</span>")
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
    ap.add_argument("--sim-slip-after", metavar="N", help="simulator: tape goes slack after N motions")
    ap.add_argument("--sim-write-offset", metavar="STEPS", help="simulator: tape written STEPS off track centre")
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
        if a.sim and a.sim_slip_after:
            cmd += ["--slip-after", a.sim_slip_after]
        if a.sim and a.sim_write_offset:
            cmd += ["--write-offset", a.sim_write_offset]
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
