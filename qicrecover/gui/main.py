"""qicrecover GUI - a step-by-step wizard for recovering a QIC cartridge.

    python -m qicrecover.gui --sim [--project DIR]                 # simulated drive, no hardware
    python -m qicrecover.gui --real --serial /dev/ttyUSB0 --project DIR   # experimental
    python -m qicrecover.gui --connect 47401                       # attach to an engine already running

The GUI never moves the tape itself: it sends requests to the engine process, which owns every safety rule.
Closing the window, or the GUI crashing, stops the tape (the engine stops on disconnect).

Layout: header (cartridge, connection, STOP) / stepper / tape map card + right column (step card, live card,
manual tape control) / footer (latest log line, expandable log).
"""
from __future__ import annotations

import argparse
import html
import os
import socket
import subprocess
import tempfile
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QLineEdit, QFrame, QHBoxLayout, QLabel, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QSizePolicy, QSpinBox,
                               QToolTip, QVBoxLayout, QWidget)

from ..drive import offset_label
from . import theme as T
from .activity import ActivityPanel, ManualPanel, NowBar
from .recover import RecoveryCard
from .conn import EngineConnection
from .tapemap import TapeMap
from .widgets import Card, Collapsible, Stepper, button, label, set_kind

STEPS = ["Setup", "Survey", "Damage map", "Re-read plan", "Gentle re-reads", "Export"]
TITLES = ["Setup", "Survey pass", "Damage map", "Re-read plan", "Gentle re-reads", "Export"]
SETUP, SURVEY, MAP, PLAN, REREAD, EXPORT = range(6)

GUIDE = {
    SETUP: ("Getting started", "<ol style='margin-left:-20px'><li>Insert the cartridge with its write-protect switch "
            "set to SAFE.</li><li>Open the drive: the app identifies the cartridge and does one short prime "
            "read.</li><li>Nothing else moves the tape until you start the survey.</li></ol>"),
    SURVEY: ("What happens next", "<ol style='margin-left:-20px'><li>Track 0 is read forward, start to end, "
             "without stopping.</li><li>The tape rests, then track 1 is read in reverse, and so on.</li>"
             "<li>The survey stops at the first track with no data.</li></ol>"
             f"<p style='color:{T.MUTED}'>Live progress and per-track results appear here once the tape moves.</p>"),
    MAP: ("Reading the map", "<p>Red blocks failed every read so far; blue ones were recovered on a later read or by "
          "combining damaged reads. Damage lined up across several tracks is usually physical, like the "
          "brake-band zone near the start of the tape.</p>"
          f"<p style='color:{T.MUTED}'>Hover any block for its read history; click a region to select it.</p>"),
    PLAN: ("Planning the re-reads", "<p>Each damaged region gets a few extra passes within a wear budget, "
           "in the track's own direction and, if the drive can, moving the head slightly off centre on later "
           "attempts."
           "</p><p>Passes start from a run-up and carry on past the region, so the tape never stops or reverses on "
           "a bad spot.</p><p>A track with damage all along it is re-read in whole passes instead, start to end in "
           "one go: one start and stop rather than one per region.</p>"),
    REREAD: ("What happens next", "<ol style='margin-left:-20px'><li>The tape is wound to a run-up point before "
             "a damaged region.</li><li>The region is read in one smooth pass, carrying on past it.</li><li>The tape "
             "rests between passes, longer before reversing.</li></ol>"
             f"<p style='color:{T.MUTED}'>Each attempt and the result for every damaged block appear here. Tick "
             "<b>Manual</b> to choose the next read yourself.</p>"),
    EXPORT: ("Finishing", "<p>Write the recovery report into the project folder. The project keeps every capture, "
             "so you can come back and re-read more later.</p>"),
}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def fmt_eta(seconds):
    if seconds is None:
        return ""
    m = seconds / 60
    if m < 1:
        return "under a minute"
    if m < 90:
        return f"about {m:.0f} min"
    return f"about {m / 60:.1f} h"


MOTION_CMDS = {"survey", "run_plan", "retry", "manual_reread", "manual_track", "manual_span", "measure_alignment",
               "first_look", "move_to"}
MANUAL_GUIDE = ("<p>Choose what to read next on the map:</p><ul style='margin-left:-20px'><li>click a damaged "
                "region (red) to re-read it,</li><li>Shift-click another region on the same track to take every "
                "damaged region from the first to that one, and read them in one pass (Ctrl-click adds or removes "
                "one region),</li><li>or click a track number to read the whole track.</li></ul>"
                "<p>The card shows what the read will cost the tape before you start, and what it recovered "
                "after. <b>Timing quality</b> above the map shows where the tape reads weakest.</p>"
                f"<p style='color:{T.MUTED}'>Every read uses the same gentle motion and safety rules as the plan. "
                "Untick Manual to go back to the plan.</p>")


class FitStack(QWidget):
    """Pages shown one at a time. Hidden pages take no space, so the step card is as tall as the page shown
    (a QStackedWidget reserves the height of its tallest page)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.pages, self.index = [], -1

    def addWidget(self, w):
        self.pages.append(w)
        self.lay.addWidget(w)
        w.setVisible(len(self.pages) - 1 == self.index)

    def setCurrentIndex(self, i):
        self.index = i
        for k, w in enumerate(self.pages):
            w.setVisible(k == i)

    def currentWidget(self):
        return self.pages[self.index] if 0 <= self.index < len(self.pages) else None


class MainWindow(QMainWindow):
    def __init__(self, port, engine_proc=None, sim=True):
        super().__init__()
        self.engine_proc = engine_proc
        self.busy = False
        self.running = None
        self.summary = {}
        self.map_pending = False
        self.current = SETUP
        self.reached_plan = False
        self.exported = False
        self.sel_track = None
        self.sel_span = None
        self.asked_after_look = False
        self.moving = False
        self.setWindowTitle("QIC tape recovery" + (" - simulated drive" if sim else ""))
        self.resize(1440, 920)
        self.setMinimumSize(1100, 720)

        self.conn = EngineConnection(port, self)
        self.conn.event.connect(self.on_event)
        self.conn.connected.connect(self.on_connected)
        self.conn.disconnected.connect(lambda: self.set_conn(False))

        root = QWidget()
        root.setObjectName("root")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(root)

        # ---- header
        header = QFrame()
        header.setObjectName("header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(20, 10, 20, 10)
        hl.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(T.svg_pixmap(T.LOGO_SVG, 22))
        hl.addWidget(logo)
        hl.addWidget(label("QIC tape recovery", "h1"))
        self.cart_chip = label("", "chip")
        self.cart_chip.hide()
        hl.addWidget(self.cart_chip)
        if sim:
            hl.addWidget(label("Simulated drive", "chip-warn"))
        hl.addStretch(1)
        self.conn_lbl = label("", rich=True)
        hl.addWidget(self.conn_lbl)
        self.stop_btn = button("■  STOP TAPE", lambda: self.conn.call("stop"), name="stop")
        hl.addWidget(self.stop_btn)
        outer.addWidget(header)

        # ---- stepper
        self.stepper = Stepper(STEPS)
        self.stepper.stepClicked.connect(self.go)
        outer.addWidget(self.stepper)
        self.cond_bar = QFrame()
        self.cond_bar.setObjectName("condbar")
        self.cond_bar.setStyleSheet("QFrame#condbar{background:#3A2E14;border-bottom:1px solid #5A4520}")
        cb = QHBoxLayout(self.cond_bar)
        cb.setContentsMargins(20, 8, 20, 8)
        cb.setSpacing(14)
        self.cond_lbl = label("", rich=True, wrap=True)
        self.cond_lbl.setStyleSheet(f"color:{T.TEXT};font-size:13px")
        cb.addWidget(self.cond_lbl, 1)
        self.cond_btn = button("Checked: continue", self.ack_condition, name="small")
        cb.addWidget(self.cond_btn)
        self.cond_bar.hide()
        outer.addWidget(self.cond_bar)
        self.now = NowBar()
        outer.addWidget(self.now)

        # ---- body: map card | right column
        body = QHBoxLayout()
        body.setContentsMargins(20, 16, 20, 16)
        body.setSpacing(16)
        outer.addLayout(body, 1)

        mapcard = Card(spacing=12)
        mh = QHBoxLayout()
        mh.setSpacing(16)
        mh.addWidget(label("Tape map", "h3"))
        mh.addWidget(label("rows = tracks, left to right = position along the tape", "muted"))
        mh.addStretch(1)
        self.mode_btns = {}
        for key, text in (("status", "Status"), ("quality", "Timing quality")):
            b = button(text, lambda _=False, k=key: self.set_map_mode(k), name="small")
            b.setCheckable(True)
            b.setChecked(key == "status")
            self.mode_btns[key] = b
            mh.addWidget(b)
        mh.addSpacing(8)
        self.stats_lbl = label("", rich=True)
        mh.addWidget(self.stats_lbl)
        mapcard.lay.addLayout(mh)
        self.map = TapeMap()
        self.map.regionSelected.connect(self.show_region)
        self.map.regionCleared.connect(self.map_hint_hide)
        self.map.trackSelected.connect(self.show_track)
        self.map.multiSelected.connect(self.show_span)
        self.map.moveRequested.connect(self.move_to)
        self.map.hoverBlocks.connect(self.on_hover_blocks)
        mapcard.lay.addWidget(self.map, 1)
        lg = QHBoxLayout()
        sq = "<span style='color:{c}'>■</span>&nbsp;{t}"
        legend = "&nbsp;&nbsp;&nbsp;&nbsp;".join(sq.format(c=c, t=t) for c, t in (
            (T.GOOD, "good"), (T.RECOVERED, "recovered"), (T.BAD, "bad"), (T.TRACK, "not read yet")))
        legend += (f"&nbsp;&nbsp;&nbsp;&nbsp;<span style='color:#4A505B'>┅</span>&nbsp;no data"
                   f"&nbsp;&nbsp;&nbsp;&nbsp;<span style='color:{T.SELECT}'>▢</span>&nbsp;selected region")
        self.legend_status = f"<span style='color:{T.MUTED};font-size:12px'>{legend}</span>"
        self.legend_lbl = label(self.legend_status, rich=True)
        lg.addWidget(self.legend_lbl)
        lg.addStretch(1)
        lg.addWidget(label("Hover: read history · click a region or a track number", "muted"))
        mapcard.lay.addLayout(lg)
        self.region_bar = QFrame()
        self.region_bar.setObjectName("regionbar")
        self.region_bar.setStyleSheet(f"QFrame#regionbar{{background:{T.ROW};border-radius:8px}}")
        rb = QHBoxLayout(self.region_bar)
        rb.setContentsMargins(12, 6, 8, 6)
        self.map_hint = label("", rich=True)
        self.map_hint.setStyleSheet(f"color:{T.BODY};font-size:13px")
        rb.addWidget(self.map_hint, 1)
        self.move_btn = button("Move tape here", self.move_to_selection, name="small")
        self.move_btn.setToolTip("Wind the tape so this spot is at the head, then stop - e.g. to take the "
                                 "cartridge out and look at or clean it. Right-click anywhere on a track for any "
                                 "other spot.")
        rb.addWidget(self.move_btn)
        self.recover_btn = button("Recover this region…", self.open_recovery, name="small")
        rb.addWidget(self.recover_btn)
        self.region_bar.hide()
        mapcard.lay.addWidget(self.region_bar)
        self.sel_region = None
        self.alignment = {}
        body.addWidget(mapcard, 1)

        rail = QWidget()
        rl = QVBoxLayout(rail)
        rl.setContentsMargins(0, 0, 4, 0)
        rl.setSpacing(16)
        topbox = QWidget()
        topbox.setObjectName("rail")
        tl = QVBoxLayout(topbox)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)
        self.step_card = self.build_step_card()
        tl.addWidget(self.step_card)
        self.recovery = RecoveryCard(self.run_action, self.conn)
        self.recovery.closed.connect(self.close_recovery)
        self.recovery.hide()
        tl.addWidget(self.recovery)
        rl.addWidget(topbox)
        self.activity = ActivityPanel()
        rl.addWidget(self.activity, 1)
        self.manual = ManualPanel(self.conn, self.run_action)
        self.manual_box = Collapsible("Manual tape control", "jog · retry", self.manual)
        rl.addWidget(self.manual_box)
        self.rail_lay = rl
        scroll = QScrollArea()
        self.rail_scroll = scroll
        scroll.setWidget(rail)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedWidth(440)
        rail.setObjectName("rail")
        scroll.viewport().setObjectName("railview")
        body.addWidget(scroll)

        # ---- log + footer
        self.logbox = QPlainTextEdit()
        self.logbox.setObjectName("log")
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(5000)
        self.logbox.setFixedHeight(190)
        self.logbox.hide()
        outer.addWidget(self.logbox)
        footer = QFrame()
        footer.setObjectName("footer")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(20, 6, 20, 6)
        fl.setSpacing(14)
        self.log_btn = button("▴  Log", self.toggle_log, name="small")
        fl.addWidget(self.log_btn)
        self.last_log = label("", rich=True)
        self.last_log.setMinimumWidth(100)
        fl.addWidget(self.last_log, 1)
        self.project_lbl = label("", "muted")
        fl.addWidget(self.project_lbl)
        outer.addWidget(footer)

        self.hover_req = None
        self.hover_timer = QTimer(self)
        self.hover_timer.setSingleShot(True)
        self.hover_timer.setInterval(90)
        self.hover_timer.timeout.connect(self.fetch_hover)
        self.map_timer = QTimer(self)
        self.map_timer.setInterval(700)
        self.map_timer.timeout.connect(lambda: self.busy and self.request_map())
        self.map_timer.start()
        self.set_conn(False)
        self.set_moving(False)
        self.update_wizard()
        self.show_guide()
        self.conn.connect_to_engine()

    # ------------------------------------------------------------------ step card
    def build_step_card(self):
        card = Card(spacing=8)
        self.step_eyebrow = label("", "eyebrow")
        self.step_title = label("", "h2")
        card.lay.addWidget(self.step_eyebrow)
        card.lay.addWidget(self.step_title)
        self.pages = FitStack()
        for build in (self.page_setup, self.page_survey, self.page_map, self.page_plan, self.page_reread,
                      self.page_export):
            self.pages.addWidget(build())
        card.lay.addWidget(self.pages)
        self.pages.setCurrentIndex(SETUP)
        self.prog = QWidget()
        pl = QVBoxLayout(self.prog)
        pl.setContentsMargins(0, 4, 0, 0)
        pl.setSpacing(6)
        row = QHBoxLayout()
        self.prog_lbl = label("", "muted")
        self.eta_lbl = label("", "muted")
        row.addWidget(self.prog_lbl)
        row.addStretch(1)
        row.addWidget(self.eta_lbl)
        pl.addLayout(row)
        self.prog_bar = QProgressBar()
        self.prog_bar.setTextVisible(False)
        pl.addWidget(self.prog_bar)
        self.prog.hide()
        card.lay.addWidget(self.prog)
        card.lay.addSpacing(6)
        nav = QHBoxLayout()
        self.back_btn = button("←  Back", lambda: self.go(self.current - 1))
        self.next_btn = button("Next  →", self.on_next)
        nav.addWidget(self.back_btn)
        nav.addStretch(1)
        nav.addWidget(self.next_btn)
        card.lay.addLayout(nav)
        card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.pages.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        return card

    def _page(self, intro, *items):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(12)
        l.addWidget(label(intro, "body", wrap=True, rich=True))
        for x in items:
            l.addWidget(x) if isinstance(x, QWidget) else l.addLayout(x)
        return w

    def _action(self, text, slot):
        b = button(text, slot, kind="primary")
        b.setProperty("big", True)
        return b

    def page_setup(self):
        self.wp_check = QCheckBox("The write-protect switch is set to SAFE")
        self.setup_btn = self._action("Open drive and prime", self.do_setup)
        self.setup_result = label("", "body", wrap=True, rich=True)
        return self._page("Setup opens the drive, identifies the cartridge and does the one-block prime read that "
                          "sets the read speed and read channel.", self.wp_check, self.setup_btn, self.setup_result)

    def page_survey(self):
        self.survey_checks = label("", "body", rich=True)
        self.survey_btn = self._action("Start survey pass", self.do_survey)
        self.survey_eta = label("", "muted", wrap=True)
        self.survey_eta.setAlignment(Qt.AlignHCenter)
        self.survey_result = label("", "body", wrap=True, rich=True)
        self.look_box = QWidget()
        lb = QVBoxLayout(self.look_box)
        lb.setContentsMargins(0, 4, 0, 0)
        lb.setSpacing(6)
        lb.addWidget(label("First look", "h3"))
        lb.addWidget(label("Before committing the tape to a full survey: read the first few percent of track 0, "
                           "stop, and look at the brake band and the head.", "muted", wrap=True))
        self.look_btn = button("First look", lambda: self.run_action("first_look"))
        lb.addWidget(self.look_btn)
        self.look_lbl = label("", "body", wrap=True, rich=True)
        lb.addWidget(self.look_lbl)
        return self._page("One continuous pass along each track, with the capture running the whole time. No drive "
                          "retries, no back-and-forth over bad spots.", self.survey_checks, self.survey_btn,
                          self.survey_eta, self.survey_result, self.look_box)

    def page_map(self):
        self.map_text = label("Run the survey first.", "body", wrap=True, rich=True)
        return self._page("Check the damage the survey found before planning re-reads.", self.map_text)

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
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        form.addRow(label("Extra passes per region", "body"), self.budget)
        form.addRow(label("Rest between motions", "body"), self.rest)
        form.addRow(label("Rest before reversing", "body"), self.rev_rest)
        self.whole = QComboBox()
        for key, text in (("auto", "Automatic"), ("always", "Whole track"), ("never", "Regions only")):
            self.whole.addItem(text, key)
        self.whole.setToolTip("Automatic: a track with many damaged regions, or whose region passes would travel "
                              "most of the track anyway, is re-read in whole passes - one start and stop instead "
                              "of one per region. Whole track: every damaged track. Regions only: never whole.")
        self.whole_tracks = QLineEdit()
        self.whole_tracks.setPlaceholderText("e.g. 3, 13")
        self.whole_tracks.setToolTip("Tracks always re-read in whole passes, whatever the choice above")
        form.addRow(label("Damaged tracks", "body"), self.whole)
        form.addRow(label("Whole passes always for tracks", "body"), self.whole_tracks)
        self.vary_off = QCheckBox("Vary the head position on later attempts")
        self.vary_off.setChecked(True)
        self.vary_note = label("", "muted", wrap=True)
        self.plan_btn = self._action("Make plan", self.do_plan)
        self.plan_text = label("", "body", wrap=True, rich=True)
        return self._page("Choose how gentle the re-reads should be.", form, self.vary_off, self.vary_note,
                          self.plan_btn, self.plan_text)

    def page_reread(self):
        self.reread_btn = self._action("Run plan", lambda: self.action_or_pause("run_plan"))
        self.reread_lbl = label("", "body", wrap=True, rich=True)
        self.manual_mode = QCheckBox("Manual: I choose what to read next")
        self.manual_mode.toggled.connect(self.on_manual_mode)
        self.manual_note = label("", "muted", wrap=True, rich=True)
        self.replan_box = QWidget()
        rb = QVBoxLayout(self.replan_box)
        rb.setContentsMargins(0, 6, 0, 0)
        rb.setSpacing(6)
        rb.addWidget(label("New plan from here", "h3"))
        rb.addWidget(label("Plan again from where things stand now, manual reads included: every damaged region "
                           "gets this many more attempts.", "muted", wrap=True))
        rr = QHBoxLayout()
        self.replan_n = QSpinBox()
        self.replan_n.setRange(1, 10)
        self.replan_n.setValue(2)
        self.replan_n.setFixedWidth(72)
        rr.addWidget(label("Attempts per region", "body"))
        rr.addWidget(self.replan_n)
        rr.addStretch(1)
        rb.addLayout(rr)
        self.replan_btn = button("Make new plan", self.do_replan)
        rb.addWidget(self.replan_btn)
        self.replan_lbl = label("", "body", wrap=True, rich=True)
        rb.addWidget(self.replan_lbl)
        return self._page("Each damaged region gets a few extra passes with rests in between, never stopping or "
                          "reversing on a bad spot.", self.reread_btn, self.reread_lbl, self.manual_mode,
                          self.manual_note, self.replan_box)

    def page_export(self):
        self.export_btn = self._action("Write tape image and report", lambda: self.run_action("export"))
        self.export_lbl = label("", "body", wrap=True, rich=True)
        return self._page("Decodes every stored capture again (the tape does not move), pools them with the reads in "
                          "any other project of this same cartridge (found by its first blocks), rebuilds what it "
                          "safely can from damaged copies, and writes a SIMH .tap image, one file per tape file, "
                          "and a report of the blocks still bad, into the project's export folder. The first run "
                          "takes a few minutes; later runs reuse what was decoded.", self.export_btn,
                          self.export_lbl)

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

    def start_step(self):
        """Where a reopened project starts. A finished survey needs no drive to look at or export, so it does not
        start on Setup (2026-12-28: reopening a project only to write its tape image forced a prime - a rewind
        and a read). Setup is still required, by the engine, before anything that moves the tape."""
        s = self.summary
        if not s.get("survey_complete"):
            return self.furthest()
        if s.get("plan_total", 0) > 0 and s.get("plan_pending", 0) == 0:
            return EXPORT
        return MAP

    def furthest(self):
        i = 0
        while i < EXPORT and self.done(i):
            i += 1
        return i

    def allowed(self):
        a = max(self.furthest(), self.current)
        if self.current == MAP and self.done(SURVEY):
            a = max(a, PLAN)
        if self.summary.get("survey_complete"):
            # a finished project can be looked at and exported without the drive (2026-12-27: reopening one
            # forced the user back through Setup). Anything that moves the tape still needs Setup - the engine
            # refuses it otherwise.
            a = EXPORT
        return a

    def go(self, i):
        if self.recovery.isVisible() and not self.busy:
            self.recovery.hide()
            self.step_card.show()
        if self.busy or i < 0 or i > self.allowed() or i == self.current:
            self.update_wizard()
            return
        self.current = i
        if i >= PLAN:
            self.reached_plan = True
        self.update_wizard()
        self.show_guide()

    def show_guide(self):
        title, text = GUIDE[self.current]
        self.activity.show_ready(title, "", text)

    def on_next(self):
        if self.current in (PLAN, REREAD) and not self.done(self.current) and not self.summary.get("plan_total"):
            self.current = EXPORT                       # no plan wanted: straight to Export
            self.update_wizard()
            self.show_guide()
            return
        if self.current == REREAD and not self.done(REREAD):
            if QMessageBox.question(self, "Skip re-reads", f"{self.summary.get('plan_pending', 0)} planned passes "
                                    "have not run yet. Skip them and go to Export?") != QMessageBox.Yes:
                return
            self.current = EXPORT
            self.update_wizard()
            self.show_guide()
            return
        self.go(self.current + 1)

    def update_wizard(self):
        far = self.allowed()
        for i, pill in enumerate(self.stepper.pills):
            pill.set_state("current" if i == self.current else "done" if self.done(i) else "todo")
            pill.setEnabled(not self.busy and i <= far)
        self.pages.setCurrentIndex(self.current)
        self.step_eyebrow.setText(f"STEP {self.current + 1} OF {len(STEPS)}")
        self.step_title.setText(TITLES[self.current])
        ready = self.done(self.current) or (self.current == MAP and self.done(SURVEY))
        skip = self.current == REREAD and not ready and self.summary.get("plan_total", 0) > 0
        # a finished survey can go straight to Export without any re-reads (2026-12-28: Next stayed greyed out on
        # the Re-read plan step when no plan was wanted)
        no_plan = (self.current in (PLAN, REREAD) and not ready and not skip
                   and bool(self.summary.get("survey_complete")))
        self.back_btn.setEnabled(self.current > 0 and not self.busy)
        self.next_btn.setVisible(self.current != EXPORT)
        self.next_btn.setText("Skip remaining  →" if skip else "Skip to Export  →" if no_plan else "Next  →")
        self.next_btn.setEnabled(not self.busy and bool(ready or skip or no_plan))
        set_kind(self.next_btn, "primary" if ready and not self.busy else None)
        actions = (self.setup_btn, self.survey_btn, self.plan_btn, self.reread_btn, self.export_btn)
        for b in actions:
            b.setEnabled(not self.busy)
            set_kind(b, None if ready else "primary")
        s = self.summary
        # survey / re-read buttons double as "Pause after this pass" while they run
        if self.busy and self.running in ("survey", "run_plan", "retry"):
            for b in (self.survey_btn, self.reread_btn):
                b.setEnabled(True)
                b.setText("Pause after this pass")
                set_kind(b, None)
        else:
            self.survey_btn.setText("Continue survey" if s.get("tracks_done") and not s.get("survey_complete")
                                    else "Start survey pass")
            self.reread_btn.setText("Continue re-reads" if 0 < s.get("plan_pending", 0) < s.get("plan_total", 0)
                                    else "Run plan")
        manual = self.manual_mode.isChecked()
        if manual and not (self.busy and self.running == "run_plan"):
            self.reread_btn.setEnabled(False)
            self.reread_btn.setToolTip("Manual mode: choose the next read on the map, or untick Manual")
        self.manual_note.setText("Click a damaged region or a track number on the map." if manual else "")
        self.manual_note.setVisible(manual)
        self.replan_btn.setEnabled(not self.busy and bool(s.get("survey_complete")))
        self.now.setVisible(self.busy)
        # first look: only before the survey has started (and while its result is fresh)
        self.look_box.setVisible(not s.get("tracks_done") and not (self.busy and self.running in ("survey", "retry"))
                                 and s.get("interrupted") != "survey")
        self.look_btn.setEnabled(not self.busy and bool(s.get("has_cartridge")))
        fl = s.get("first_look")
        if fl and not self.look_lbl.text():
            self.show_first_look(fl)
        self.show_condition(s.get("condition"))
        have = bool(s.get("has_cartridge"))
        mark = (lambda ok: f"<span style='color:{T.GOOD_FG}'>✓</span>" if ok else
                f"<span style='color:{T.FAINT}'>○</span>")
        self.survey_checks.setText("<table cellspacing=4>" + "".join(
            f"<tr><td>{mark(have)}&nbsp;&nbsp;</td><td>{t}</td></tr>" for t in (
                "Cartridge write-protected (SAFE)", "Drive primed: read speed and channel set",
                "Flux capture ready")) + "</table>")
        eta = (s.get("eta") or {})
        scale = float((s.get("capabilities") or {}).get("time_scale", 1) or 1)
        if eta.get("survey_s") and not s.get("survey_complete"):
            self.survey_eta.setText(f"Up to {fmt_eta(eta['survey_s'] / scale)}, with rests between tracks" +
                                    (f" (simulator running {scale:g}× faster)" if scale != 1 else ""))
        else:
            self.survey_eta.setText("")
        self.manual.update_state(summary=s, busy=self.busy)
        locked = bool(s.get("slip_lock"))
        self.manual_box.set_alert(locked)
        # during a slip safety stop the manual controls move up under the step card, and automatic reading
        # buttons are disabled (the engine would refuse them anyway)
        want = 1 if locked else 2
        if self.rail_lay.indexOf(self.manual_box) != want:
            self.rail_lay.removeWidget(self.manual_box)
            self.rail_lay.insertWidget(want, self.manual_box)
        if locked:
            self.manual_box.set_open(True)
            for b in (self.survey_btn, self.reread_btn):
                b.setEnabled(False)
                b.setToolTip("Locked by the tape-slip safety stop: take up the slack, then Retry")
            QTimer.singleShot(0, lambda: self.rail_scroll.ensureWidgetVisible(self.manual_box))
        else:
            for b in (self.survey_btn, self.reread_btn):
                b.setToolTip("")
            if s.get("interrupted") and not self.busy:
                self.manual_box.set_open(True)

    # ------------------------------------------------------------------ actions
    def do_setup(self):
        if not self.wp_check.isChecked():
            QMessageBox.warning(self, "Write-protect", "Set the cartridge to SAFE and tick the box first.")
            return
        self.run_action("setup", write_protected=True)

    def do_replan(self):
        """Back to automatic with a fresh plan: Manual off, plan rebuilt from the current state."""
        self.manual_mode.blockSignals(True)
        self.manual_mode.setChecked(False)
        self.manual_mode.blockSignals(False)
        if self.recovery.isVisible():
            self.close_recovery()
        self.replanning = True
        self.run_action("make_plan", extra=self.replan_n.value())

    def do_plan(self):
        self.conn.call("settings", min_rest_s=self.rest.value(), reverse_rest_s=self.rev_rest.value(),
                       wear_budget=self.budget.value(), vary_head_offset=self.vary_off.isChecked(),
                       whole_track=self.whole.currentData(), whole_track_tracks=self.whole_tracks.text())
        self.run_action("make_plan", budget=self.budget.value())

    def action_or_pause(self, cmd):
        if self.busy and self.running in ("survey", "run_plan", "retry"):
            self.conn.call("pause")
            for b in (self.survey_btn, self.reread_btn):
                b.setText("Pausing after this pass...")
                b.setEnabled(False)
            return
        self.run_action(cmd)

    def run_action(self, cmd, **args):
        if self.busy:
            return
        c = self.summary.get("condition")
        if c and cmd in MOTION_CMDS:
            if QMessageBox.question(self, "Tape or head condition", c["text"] + "\n\nHave you checked the head and "
                                    "the tape, and do you want to go on reading?") != QMessageBox.Yes:
                return
            self.conn.call("ack_condition")
            self.summary["condition"] = None
            self.show_condition(None)
        self.busy = True
        self.running = cmd
        self.recovery.set_busy(True, cmd)
        self.recover_btn.setEnabled(False)
        self.move_btn.setEnabled(False)
        self.update_wizard()
        self.conn.call(cmd, callback=lambda ev, cmd=cmd: self.on_action_done(cmd, ev), **args)

    def on_action_done(self, cmd, ev):
        replan = cmd == "make_plan" and getattr(self, "replanning", False)
        if cmd == "make_plan":
            self.replanning = False
        self.busy = False
        self.running = None
        self.recovery.set_busy(False)
        self.recover_btn.setEnabled(True)
        self.move_btn.setEnabled(True)
        self.prog.hide()
        ok = ev.get("ok")
        if not ok and ev.get("error") != "stopped":
            QMessageBox.warning(self, cmd, ev.get("error", "?"))
        if ok and cmd == "retry":
            cmd = "survey" if self.current <= SURVEY else "run_plan"
        res = ev.get("result") or {}
        if ok and cmd == "setup":
            self.show_cartridge(res["cartridge"])
            self.setup_result.setText(f"<span style='color:{T.OK_FG}'>✓</span> Drive ready and cartridge "
                                      "identified.")
        elif ok and cmd == "survey":
            b = res.get("blocks", {})
            self.survey_result.setText(
                f"<span style='color:{T.OK_FG}'>✓</span> Survey finished: {b.get('good', 0):,} good, "
                f"{b.get('recovered', 0):,} recovered, <b>{b.get('bad', 0):,} bad</b> in {res.get('regions', 0)} "
                "damaged regions." if res.get("survey_complete") else "Survey paused.")
        elif ok and replan:
            n = len(res)
            self.replan_lbl.setText(f"<span style='color:{T.OK_FG}'>✓</span> New plan: {n} pass{'es' if n != 1 else ''}"
                                    ". Press <b>Run plan</b> to start it; tick Manual again at any time."
                                    if n else f"<span style='color:{T.OK_FG}'>✓</span> Nothing left to re-read.")
            self.reread_lbl.setText("")
            self.show_guide()
        elif ok and cmd == "make_plan":
            reg_steps = [s for s in res if s.get("kind") != "track"]
            trk_steps = [s for s in res if s.get("kind") == "track"]
            regions = len({x for s in reg_steps for x in (s.get("regions") or [s.get("region")])})
            spans = sum(1 for s in reg_steps if s.get("kind") == "span")
            offs = sorted({s.get("offset", 0) for s in reg_steps})
            parts = []
            if trk_steps:
                why = {}
                for st in trk_steps:
                    why.setdefault(st["track"], st.get("why", ""))
                parts.append(f"{len(trk_steps)} whole-track passes over track{'s' if len(why) > 1 else ''} " +
                             ", ".join(f"{t} ({html.escape(w)})" for t, w in sorted(why.items())))
            if reg_steps:
                parts.append(f"{len(reg_steps)} region passes over {regions} regions" +
                             (f" ({spans} of them reading nearby regions together)" if spans else "") +
                             (f", head offsets {', '.join(f'{o:+d}' if o else '0' for o in offs)}"
                              if len(offs) > 1 else ""))
            base = (f"<span style='color:{T.OK_FG}'>✓</span> " + "; ".join(parts) + "."
                    if res else f"<span style='color:{T.OK_FG}'>✓</span> Nothing to re-read.")
            self.plan_text.setText(base)

            def cost(ev, base=base):
                c = ((ev.get("result") or {}).get("summary") or {}).get("plan_cost")
                if not c or not res:
                    return
                o = c["track_order"]
                self.plan_text.setText(
                    base + f"<br><span style='color:{T.MUTED}'>Tape cost: about <b>{c['feet']:,} ft</b> of travel and "
                    f"<b>{c['starts']}</b> motor starts, read in sweeps along the tape" +
                    (f" (track by track it would be {o['feet']:,} ft, {o['starts']} starts)"
                     if o["feet"] != c["feet"] else "") + ".</span>")
            self.conn.call("status", callback=cost)
        elif ok and cmd == "run_plan":
            b = res.get("blocks", {})
            self.reread_lbl.setText(
                (f"<span style='color:{T.OK_FG}'>✓</span> " if not res.get("plan_pending") else "Paused. ") +
                f"{b.get('recovered', 0):,} blocks recovered; <b>{b.get('bad', 0):,}</b> still bad.")
        elif ok and cmd in ("manual_reread", "manual_track", "manual_span"):
            self.recovery.show_result(res)
        elif ok and cmd == "first_look":
            if res.get("read") is not None:
                self.show_first_look(res)
        elif ok and cmd == "export":
            self.exported = True
            txt = f"<span style='color:{T.OK_FG}'>✓</span> Report written: <code>{html.escape(res['report'])}</code>"
            if res.get("tap"):
                bad = "".join(f"<br>&nbsp;&nbsp;tape block {x:,} ({html.escape(w)}, {html.escape(f)})"
                              for x, w, f in (res.get("bad_blocks") or [])[:20])
                txt += (f"<br><span style='color:{T.OK_FG}'>✓</span> Tape image: <code>{html.escape(res['tap'])}"
                        f"</code><br>{res['blocks']:,} blocks in {res['files']} tape files; "
                        f"<b>{res['bad']}</b> still bad" + (":" + bad if bad else "."))
                if res.get("combined"):
                    txt += ("<br>Reads pooled from other projects of this cartridge: " +
                            ", ".join(html.escape(c) for c in res["combined"]))
                for a, info in res.get("repaired") or []:
                    txt += f"<br><span style='color:{T.OK_FG}'>✓</span> Block {a:,} rebuilt from damaged copies"
            self.export_lbl.setText(txt)
        if "blocks" in res:
            self.update_summary(res)
        self.conn.call("status", callback=self.on_status)
        self.request_map()

    # ------------------------------------------------------------------ engine events
    def set_conn(self, ok):
        dot = T.GOOD_FG if ok else T.BAD
        text = ("Engine connected · tape " + ("moving" if self.moving else "stopped")) if ok else \
            "Engine disconnected"
        self.conn_lbl.setText(f"<span style='color:{dot}'>●</span>&nbsp;<span style='color:{T.MUTED};"
                              f"font-size:12px'>{text}</span>")
        self.connected = ok

    def set_moving(self, on):
        self.moving = on
        if self.stop_btn.property("moving") != on:
            self.stop_btn.setProperty("moving", on)
            T.repolish(self.stop_btn)
        self.set_conn(getattr(self, "connected", False))

    def on_connected(self):
        self.set_conn(True)
        self.conn.call("status", callback=lambda ev: self.on_status(ev, first=True))
        self.conn.call("activity", callback=self.on_first_activity)
        self.request_map()

    def on_first_activity(self, ev):
        a = ev.get("result") or {}
        if a.get("phase") not in (None, "idle"):
            self.activity.on_activity(a)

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
            self.current = self.start_step()
            self.show_guide()
        self.update_wizard()

    def request_map(self):
        if self.map_pending or not self.conn.is_connected():
            return
        self.map_pending = True
        self.conn.call("map", callback=self.on_map, quality=self.map.mode == "quality")

    def on_map(self, ev):
        self.map_pending = False
        data = ev.get("result")
        if not data or not data.get("cartridge"):
            return
        self.alignment = data.get("alignment") or {}
        self.map.set_data(data)
        if self.sel_track is not None:
            self.show_track(self.sel_track, auto=False)
        if self.map.mode == "quality":
            self.update_quality_legend(data.get("quality"))
        self.show_cartridge(data["cartridge"])
        self.update_summary(data["summary"])
        regions = data["regions"]
        if regions:
            worst = sorted(regions, key=lambda r: -r["unrecovered"])[:6]
            rows = "".join(f"<tr><td>{r['id']}</td><td>{r['track']}</td><td>{r['first_addr']:,}"
                           + (f"–{r['last_addr']:,}" if r['last_addr'] != r['first_addr'] else "") + "</td>"
                           f"<td>{r['unrecovered']}/{r['blocks']}</td></tr>" for r in worst)
            th = f"<th align=left style='color:{T.MUTED};font-weight:500'>"
            self.map_text.setText(f"<b>{len(regions)}</b> damaged regions, "
                                  f"<b>{self.summary.get('unrecovered', 0):,}</b> blocks still bad. Worst first:"
                                  f"<table cellspacing=6><tr>{th}Region</th>{th}Track</th>{th}Blocks</th>{th}Bad</th></tr>"
                                  + rows + "</table>")
        elif self.summary.get("survey_complete"):
            self.map_text.setText(f"<span style='color:{T.OK_FG}'>✓</span> No damaged blocks: nothing to re-read.")

    def show_cartridge(self, c):
        self.cart_chip.setText(f"{c['format']} · {c['tracks']} tracks · {c['blocks_per_track']:,} blocks/track")
        self.cart_chip.show()

    def update_summary(self, s):
        if not s:
            return
        self.summary = s
        b = s.get("blocks", {})
        mono = f"font-family:{T.MONO_CSS};font-size:13px"
        self.stats_lbl.setText(
            f"<span style='{mono}'><span style='color:{T.GOOD_FG}'>■</span> {b.get('good', 0):,} good&nbsp;&nbsp;"
            f"&nbsp;<span style='color:{T.RECOVERED}'>■</span> {b.get('recovered', 0):,} recovered&nbsp;&nbsp;"
            f"&nbsp;<span style='color:{T.BAD}'>■</span> {b.get('bad', 0):,} bad&nbsp;&nbsp;&nbsp;"
            f"<span style='color:{T.MUTED}'>{s.get('passes', 0)} passes</span></span>")
        if s.get("project"):
            self.project_lbl.setText("Project: " + s["project"].replace(os.path.expanduser("~"), "~"))
        caps = s.get("capabilities") or {}
        if self.recovery.isVisible():
            self.recovery.set_caps(caps)
        n = int(caps.get("head_offset_steps", 0))
        self.vary_off.setEnabled(n > 0)
        self.vary_note.setText(f"Centre first, then up to {offset_label(n, caps).replace('+', '±')} either side." if n else
                               "Head offset isn't available on this drive yet, so attempts vary only direction.")
        if not self.busy:
            self.update_wizard()
        else:
            self.manual.update_state(summary=s)

    def update_progress(self, ev):
        if not ev.get("total") or ev["phase"] not in ("survey", "reread"):
            return
        self.prog.show()
        self.prog_bar.setMaximum(ev["total"])
        self.prog_bar.setValue(ev.get("done") or 0)
        self.prog_lbl.setText(f"Plan step {ev['done']} of {ev['total']}" if ev["phase"] == "reread" else
                              f"{ev['done']} of up to {ev['total']} tracks surveyed")
        eta = (self.summary.get("eta") or {}).get("plan_s" if ev["phase"] == "reread" else "survey_s")
        scale = float((self.summary.get("capabilities") or {}).get("time_scale", 1) or 1)
        self.eta_lbl.setText(f"{fmt_eta(eta / scale)} left" if eta else "")

    def map_hint_hide(self):
        self.region_bar.hide()
        self.sel_region = None
        self.sel_span = None
        self.sel_track = None
        if self.recovery.isVisible():
            self.recovery.set_region(None)

    def show_region(self, r):
        self.sel_region, self.sel_track, self.sel_span = r, None, None
        self.map.sel_track = None
        self.map_hint.setText(f"<span style='color:{T.SELECT}'>▢</span>&nbsp; <b>Region {r['id']}</b> · track "
                              f"{r['track']} · blocks {r['first_addr']:,}–{r['last_addr']:,} · "
                              f"<b>{r['unrecovered']}</b> of {r['blocks']} still bad · attempts "
                              f"{r['passes']} of {r['budget']} · passed over {r.get('wear', 0)}×")
        self.recover_btn.setText("Recover this region…")
        self.move_btn.setVisible(True)
        self.region_bar.show()
        self.recover_btn.setEnabled(not self.busy)
        if self.recovery.isVisible():
            self.recovery.set_region(r, self.alignment.get(f"{r['track']}:{round(r['start'])}"))
        elif self.in_manual() and not self.busy:
            self.open_recovery()

    def span_info(self, regs):
        live = [r for r in (self.map.data or {}).get("regions", []) if r["track"] == regs[0]["track"] and
                r["start"] >= regs[0]["start"] and r["end"] <= regs[-1]["end"] and r["unrecovered"] > 0]
        return {"track": regs[0]["track"], "span": [r["id"] for r in regs], "regions": len(live),
                "bad": sum(r["unrecovered"] for r in live), "first": regs[0]["first_addr"],
                "last": regs[-1]["last_addr"],
                "budget_left": min((r["budget"] - r["passes"] for r in live), default=0)}

    def show_span(self, regs):
        """Several regions of one track picked with Ctrl/Shift-click: read them in one pass."""
        self.sel_region, self.sel_track = None, None
        if not regs:                          # every region of the group recovered
            prev = self.recovery.track if self.recovery.isVisible() else None
            self.sel_span = None
            if prev is not None and "span" in prev:
                self.recovery.set_track({**prev, "span": [], "regions": 0, "bad": 0})
            self.region_bar.hide()
            return
        self.sel_span = regs
        i = self.span_info(regs)
        self.map_hint.setText(f"<span style='color:{T.SELECT}'>▢</span>&nbsp; <b>{len(regs)} region{'s' if len(regs) != 1 else ''}"
                              "</b> · track "
                              f"{i['track']} · blocks {i['first']:,}–{i['last']:,} · <b>{i['bad']:,}</b> still bad "
                              f"in {i['regions']} damaged region{'s' if i['regions'] != 1 else ''}")
        self.recover_btn.setText("Read these together…")
        self.move_btn.setVisible(True)
        self.region_bar.show()
        self.recover_btn.setEnabled(not self.busy and i["bad"] > 0)
        if self.recovery.isVisible():
            self.recovery.set_track(i)
        elif self.in_manual() and not self.busy and i["bad"]:
            self.open_recovery()

    def move_to(self, track, addr):
        if self.busy:
            return
        self.run_action("move_to", track=track, addr=addr)

    def move_to_selection(self):
        span = getattr(self, "sel_span", None)
        r = self.sel_region or (span[0] if span else None)
        if r is not None:
            self.move_to(r["track"], (r["first_addr"] + r["last_addr"]) // 2)

    def in_manual(self):
        return self.manual_mode.isChecked() and self.current == REREAD

    def track_info(self, t):
        regs = [r for r in (self.map.data or {}).get("regions", []) if r["track"] == t and r["unrecovered"] > 0]
        return {"track": t, "regions": len(regs), "bad": sum(r["unrecovered"] for r in regs),
                "budget_left": min((r["budget"] - r["passes"] for r in regs), default=0)}

    def show_track(self, t, auto=True):
        self.sel_track, self.sel_region, self.sel_span = t, None, None
        self.map.select_track(t)
        i = self.track_info(t)
        self.map_hint.setText(f"<span style='color:{T.SELECT}'>▢</span>&nbsp; <b>Track {t}</b> · "
                              + (f"<b>{i['bad']:,}</b> blocks still bad in {i['regions']} damaged region"
                                 f"{'s' if i['regions'] != 1 else ''}" if i["bad"] else "no damaged blocks left"))
        self.recover_btn.setText("Read this track…")
        self.move_btn.setVisible(False)
        self.region_bar.show()
        self.recover_btn.setEnabled(not self.busy and i["bad"] > 0)
        if self.recovery.isVisible():
            self.recovery.set_track(i)
        elif auto and self.in_manual() and not self.busy and i["bad"]:
            self.open_recovery()

    def on_manual_mode(self, on):
        if on and self.busy and self.running == "run_plan":
            self.conn.call("pause")
            self.reread_btn.setText("Pausing after this pass...")
            self.reread_btn.setEnabled(False)
        if on:
            self.activity.show_ready("Manual re-reads", "", MANUAL_GUIDE)
        else:
            if self.recovery.isVisible() and not self.busy:
                self.close_recovery()
            self.show_guide()
        self.update_wizard()

    def set_map_mode(self, mode):
        for k, b in self.mode_btns.items():
            b.setChecked(k == mode)
        self.map.set_mode(mode)
        if mode == "status":
            self.legend_lbl.setText(self.legend_status)
        else:
            self.update_quality_legend((self.map.data or {}).get("quality"))
        self.request_map()

    def update_quality_legend(self, q):
        from .tapemap import QSTEPS
        ref = (q or {}).get("ref")
        if not ref:
            self.legend_lbl.setText(f"<span style='color:{T.MUTED};font-size:12px'>Timing quality: no clean reads "
                                    "yet</span>")
            return
        cells = "".join(f"<span style='color:{c}'>■</span>" for _, c in QSTEPS)
        self.legend_lbl.setText(
            f"<span style='color:{T.MUTED};font-size:12px'>Timing quality (latest clean read):&nbsp; typical "
            f"{ref:.0f}&nbsp;{cells}&nbsp;under {0.55 * ref:.0f}&nbsp;&nbsp;&nbsp;&nbsp;<span style='color:{T.BAD}'>■"
            "</span>&nbsp;bad</span>")

    def show_condition(self, c):
        if not c:
            self.cond_bar.hide()
            return
        self.cond_lbl.setText(f"<b style='color:{T.SELECT}'>⚠ Condition monitor</b>&nbsp; "
                              f"{html.escape(c.get('text', ''))}")
        self.cond_bar.show()

    def ack_condition(self):
        self.conn.call("ack_condition", callback=lambda ev: self.conn.call("status", callback=self.on_status))
        self.summary["condition"] = None
        self.show_condition(None)

    def show_first_look(self, r):
        q = f", timing quality <b>{r['quality']:.0f}</b>" if r.get("quality") is not None else ""
        col = T.BAD_FG if r.get("bad") else T.OK_FG
        self.look_lbl.setText(f"<span style='color:{T.OK_FG}'>✓</span> {r['read']:,} blocks read "
                              f"(about {r.get('feet', 0)} ft), <b style='color:{col}'>{r['bad']} bad</b>{q}. Check the "
                              "brake band and the head now. If you take the cartridge out, run Setup again after "
                              "putting it back.")

    def do_survey(self):
        s = self.summary
        if not (self.busy and self.running == "survey") and s.get("first_look") and not s.get("tracks_done") \
                and not self.asked_after_look:
            q = QMessageBox.question(self, "After the first look", "Did you take the cartridge out after the first "
                                     "look?\n\nIf so, run Setup again first: the drive rewound the tape when it "
                                     "went back in.", QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if q == QMessageBox.Cancel:
                return
            self.asked_after_look = True
            if q == QMessageBox.Yes:
                self.current = SETUP
                self.update_wizard()
                self.show_guide()
                return
        self.action_or_pause("survey")

    # ------------------------------------------------------------------ manual recovery
    def open_recovery(self):
        r = self.sel_region
        span = getattr(self, "sel_span", None)
        if (r is None and self.sel_track is None and not span) or self.busy:
            return
        self.recovery.set_caps(self.summary.get("capabilities") or {})
        if span:
            self.recovery.set_track(self.span_info(span))
        elif r is None:
            self.recovery.set_track(self.track_info(self.sel_track))
        else:
            self.recovery.set_region(r, self.alignment.get(f"{r['track']}:{round(r['start'])}"))
        self.recovery.set_busy(self.busy)
        self.step_card.hide()
        self.recovery.show()
        if self.in_manual():
            self.activity.show_ready("Manual re-reads", "", MANUAL_GUIDE)
            return
        self.activity.show_ready("Manual recovery", "",
                                 "<ol style='margin-left:-20px'><li>Optionally measure head alignment: short "
                                 "passes over good tape before the damage, one pair per head offset.</li><li>Re-read "
                                 "the region, or the whole track, with the head offset and number of passes you "
                                 "choose.</li></ol>"
                                 f"<p style='color:{T.MUTED}'>Every pass uses the same gentle motion and safety rules "
                                 "as the plan.</p>")

    def close_recovery(self):
        if self.busy:
            return
        self.recovery.hide()
        self.step_card.show()
        if self.in_manual():
            self.activity.show_ready("Manual re-reads", "", MANUAL_GUIDE)
        else:
            self.show_guide()

    def on_event(self, ev):
        e = ev.get("event")
        if e == "log":
            self.log(ev["msg"], ev.get("level", "info"))
        elif e == "activity":
            self.activity.on_activity(ev)
            self.now.on_activity(ev)
            self.update_progress(ev)
        elif e == "head":
            self.map.set_head(ev["track"], ev["pos"], ev.get("direction"), ev.get("addr"))
            self.activity.on_head(ev)
            self.now.on_head(ev, ((self.map.data or {}).get("cartridge") or {}).get("track_length"))
            self.manual.set_position(ev["pos"])
            self.set_moving(ev.get("direction") is not None)
        elif e == "detail":
            self.activity.on_detail(ev["text"])
            self.now.on_detail(ev["text"])
        elif e == "rest":
            self.activity.on_rest(ev)
            self.now.on_rest(ev)
        elif e == "results":
            self.activity.on_results(ev["items"], ev.get("counts"))
        elif e == "alignment_point":
            if self.recovery.isVisible():
                self.recovery.on_point(ev)
                nxt = [o for o in self.recovery.chart.offsets if o not in self.recovery.chart.values]
                order = sorted(nxt, key=lambda o: (abs(o), -o))
                self.recovery.chart.measuring = order[0] if order else None
        elif e == "alignment":
            if self.recovery.isVisible():
                self.recovery.set_alignment(ev)
        elif e == "condition":
            self.summary["condition"] = ev
            self.show_condition(ev)
        elif e == "motion":
            self.set_moving(ev.get("what") in ("start", "jog"))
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
        pill = {"good": ("#22361E", T.OK_FG), "recovered": ("#1E2F4D", "#9BC2FF"),
                "bad": ("#4A2420", T.BAD_FG)}.get(state, ("#262A32", T.BODY))
        lines = [f"<b style='font-size:13px'>Track {i['track']} · block {i['addr']:,}</b>"]
        if a1 > a0:
            rc = i["range_counts"]
            lines.append(f"<span style='color:{T.MUTED};font-size:11px'>this pixel covers blocks {a0:,}–{a1:,}: " +
                         ", ".join(f"{v} {k}" for k, v in rc.items()) + " (showing the worst)</span>")
        how = {"multipass": "combined damaged reads", "dpll-retry": "tracking-PLL retry",
               "flux": "clean read"}.get(i.get("src"), i.get("src") or "")
        st = (f"<span style='background:{pill[0]};color:{pill[1]};font-weight:600'>&nbsp;{state.capitalize()}"
              "&nbsp;</span>")
        if state == "bad":
            st += f"&nbsp; {i['missing']} of {i['total']} bytes still failing"
            if i.get("src") == "unverified":
                st += (f"<br><span style='color:{T.MUTED};font-size:11px'>The damaged bytes differ between reads, but "
                       "no combination passes the CRC check (as the export does it) yet.</span>")
        elif state == "recovered":
            st += f"&nbsp; {how}" + (", CRC checked" if i.get("verify") else "")
        lines.append(st)
        r = self.map.region_for(i["track"], i["addr"])
        if r:
            lines.append(f"<span style='color:{T.MUTED}'>Region {r['id']}: {r['unrecovered']} of {r['blocks']} "
                         f"still bad · attempts {r['passes']} of {r['budget']} · passed over {r.get('wear', 0)}×"
                         "</span>")
        reads = i["reads"]
        if reads:
            rows = []
            for rd in reads[-10:]:
                res = (f"<span style='color:{T.OK_FG}'>ok</span>" + (f" ({rd['source']})" if rd["source"] != "flux"
                                                                     else "") if rd["ok"] else
                       f"<span style='color:{T.BAD_FG}'>{rd['bad']} bad</span>")
                off = f"{rd['offset']:+d}" if rd["offset"] else "0"
                qv = rd.get("quality", -1)
                qcol = (f"<span style='color:{T.MUTED}'>–</span>" if qv is None or qv < 0 else
                        f"{qv:.0f}" + (f"<span style='color:{T.BAD_FG}'> ({rd['missing']} miss)</span>"
                                       if rd.get("missing") else ""))
                kind = {"reread": "re-read"}.get(rd["kind"], rd["kind"])
                d = {"forward": "fwd", "reverse": "rev"}.get(rd["direction"], rd["direction"])
                rows.append(f"<tr><td>{rd['pass']}</td><td>{kind}</td><td>{d}</td><td>{off}</td><td>{qcol}</td>"
                            f"<td>{res}</td></tr>")
            th = f"<th align=left style='color:{T.MUTED};font-weight:400'>"
            more = (f"<br><span style='color:{T.MUTED}'>… {len(reads) - 10} earlier reads not shown</span>"
                    if len(reads) > 10 else "")
            lines.append(f"<table cellspacing=3 style=\"font-family:{T.MONO_CSS};font-size:11px\">"
                         f"<tr>{th}pass</th>{th}kind</th>{th}dir</th>{th}off</th>{th}quality</th>{th}result</th></tr>"
                         + "".join(rows) + "</table>" + more)
        else:
            lines.append(f"<span style='color:{T.MUTED}'>Not read yet</span>")
        text = "<br>".join(lines)
        QToolTip.showText(key[3], text.replace("<br><table", "<table"), self.map)

    # ------------------------------------------------------------------ log
    def toggle_log(self):
        on = not self.logbox.isVisible()
        self.logbox.setVisible(on)
        self.log_btn.setText(("▾" if on else "▴") + "  Log")

    def log(self, msg, level="info"):
        color = {"error": T.BAD_FG, "warn": "#EF9F27"}.get(level, T.BODY)
        stamp = time.strftime("%H:%M:%S")
        self.logbox.appendHtml(f"<span style='color:{color}'>{stamp}  {html.escape(msg)}</span>")
        self.logbox.moveCursor(QTextCursor.End)
        short = msg if len(msg) < 150 else msg[:147] + "..."
        col = color if level != "info" else T.MUTED
        self.last_log.setText(f"<span style=\"font-family:{T.MONO_CSS};font-size:12px;color:{col}\">{stamp}&nbsp;&nbsp;"
                              f"{html.escape(short)}</span>")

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
    g = ap.add_mutually_exclusive_group()          # none given: the start window asks
    g.add_argument("--sim", action="store_true")
    g.add_argument("--real", action="store_true")
    g.add_argument("--connect", type=int, metavar="PORT", help="attach to a running engine")
    ap.add_argument("--project", help="project folder (default with --sim/--real: ~/qic-projects/<date-time>)")
    ap.add_argument("--serial", default="/dev/ttyUSB0")
    ap.add_argument("--tape", default="/dev/nst0", help="real drive: non-rewinding tape device")
    ap.add_argument("--rate", default="16m", help="real drive: analyzer sample rate, e.g. 12m (default 16m)")
    ap.add_argument("--capture-tmp", metavar="DIR", help="real drive: capture to DIR (e.g. /dev/shm) first")
    ap.add_argument("--speedup", default="40")
    ap.add_argument("--blocks-per-track", default="6000")
    ap.add_argument("--sim-slip-after", metavar="N", help="simulator: tape goes slack after N motions")
    ap.add_argument("--sim-head-fouling", metavar="N", help="simulator: head picks up oxide after N passes")
    ap.add_argument("--sim-write-offset", metavar="STEPS", help="simulator: tape written STEPS off track centre")
    ap.add_argument("--sim-dropout", metavar="RATE", help="simulator: analyzer dropout rate (0 = never)")
    ap.add_argument("--screenshot", help=argparse.SUPPRESS)
    a, qt_args = ap.parse_known_args(argv)

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("QIC tape recovery")
    T.apply(app)
    if not (a.sim or a.real or a.connect):
        from .start import StartDialog
        dlg = StartDialog()
        if dlg.exec() != StartDialog.Accepted:
            return 0
        c = dlg.choice()
        a.sim, a.real = c["mode"] == "sim", c["mode"] == "real"
        a.serial, a.tape, a.project = c["serial"], c["tape"], c["project"]
    if not a.project:
        a.project = os.path.expanduser("~/qic-projects/" + time.strftime("%Y%m%d-%H%M%S"))
    proc = None
    if a.connect:
        port = a.connect
    else:
        port = free_port()
        cmd = [sys.executable, "-m", "qicrecover.server", "--project", a.project, "--port", str(port)]
        cmd += (["--sim", "--speedup", a.speedup, "--blocks-per-track", a.blocks_per_track] if a.sim
                else ["--real", "--serial", a.serial, "--tape", a.tape, "--rate", a.rate]
                + (["--capture-tmp", a.capture_tmp] if a.capture_tmp else []))
        if a.sim and a.sim_slip_after:
            cmd += ["--slip-after", a.sim_slip_after]
        if a.sim and a.sim_head_fouling:
            cmd += ["--head-fouling", a.sim_head_fouling]
        if a.sim and a.sim_write_offset:
            cmd += ["--write-offset", a.sim_write_offset]
        if a.sim and a.sim_dropout is not None:
            cmd += ["--dropout", a.sim_dropout]
        cmd += ["--exit-with-parent"]
        err = tempfile.TemporaryFile(mode="w+")
        proc = subprocess.Popen(cmd, stderr=err,
                                cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        t0 = time.time()
        while time.time() - t0 < 1.5 and proc.poll() is None:    # a lock refusal comes at once
            time.sleep(0.05)
        if proc.poll() is not None:
            err.seek(0)
            msg = err.read().strip().splitlines()
            QMessageBox.critical(None, "QIC tape recovery",
                                 (msg[-1] if msg else f"the engine did not start (exit {proc.returncode})"))
            return 1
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
