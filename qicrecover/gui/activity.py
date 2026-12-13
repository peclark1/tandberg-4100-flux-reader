"""Activity panel: what the engine is doing right now, the current attempt, and a feed of block results."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar,
                               QVBoxLayout, QWidget)

PHASES = {  # pill text, accent colour
    "idle": ("IDLE", "#888780"), "survey": ("SURVEY", "#378ADD"), "reread": ("RE-READ", "#7F77DD"),
    "position": ("POSITIONING", "#378ADD"), "rest": ("RESTING", "#BA7517"), "decode": ("DECODING", "#1D9E75"),
    "done": ("DONE", "#639922"), "stopped": ("STOPPED", "#A32D2D"), "interlock": ("SAFETY STOP", "#A32D2D"),
    "setup": ("SETUP", "#378ADD"), "manual": ("MANUAL", "#D85A30"),
}


class AttemptStrip(QWidget):
    """Run-up -> damaged blocks -> run-out, with the head moving through it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.strip = None
        self.region = None
        self.addrs = None
        self.pos = None
        self.setMinimumHeight(54)

    def set(self, strip, region_pos, addrs, pos):
        self.strip, self.region, self.addrs, self.pos = strip, region_pos, addrs, pos
        self.update()

    def clear(self):
        self.strip = None
        self.update()

    def paintEvent(self, _):
        if not self.strip:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        text = self.palette().text().color()
        a, b = self.strip
        w = self.width() - 20

        def x(pos):  # left = start of the run-up, whatever the direction of travel
            f = (pos - a) / (b - a) if b != a else 0
            return 10 + max(0.0, min(1.0, f)) * w

        y, h = 22, 14
        p.fillRect(QRectF(10, y, w, h), QColor("#B4B2A9"))
        r0, r1 = sorted((x(self.region[0]), x(self.region[1])))
        p.fillRect(QRectF(r0, y, max(3.0, r1 - r0), h), QColor("#E24B4A"))
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * 0.85)
        p.setFont(f)
        p.setPen(text)
        p.drawText(QRectF(10, 0, 200, 18), Qt.AlignLeft | Qt.AlignVCenter, "run-up")
        p.drawText(QRectF(r0 - 100, 0, max(200.0, r1 - r0 + 200), 18), Qt.AlignHCenter | Qt.AlignVCenter,
                   f"damaged blocks {self.addrs[0]:,}-{self.addrs[1]:,}")
        p.drawText(QRectF(w - 190, 0, 200, 18), Qt.AlignRight | Qt.AlignVCenter, "run-out")
        p.drawText(QRectF(10, y + h + 2, w, 16), Qt.AlignHCenter | Qt.AlignVCenter, "direction of travel  →")
        if self.pos is not None:
            hx = x(self.pos)
            p.setPen(QPen(text, 2))
            p.drawLine(QPointF(hx, y - 3), QPointF(hx, y + h + 3))
            p.setBrush(text)
            p.drawPolygon(QPolygonF([QPointF(hx - 6, y - 10), QPointF(hx + 6, y - 10), QPointF(hx, y - 3)]))


class ActivityPanel(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("activity")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        top = QHBoxLayout()
        self.pill = QLabel()
        self.pill.setAlignment(Qt.AlignCenter)
        self.pill.setMinimumWidth(120)
        self.headline = QLabel("Idle")
        f = self.headline.font()
        f.setPointSizeF(f.pointSizeF() * 1.6)
        f.setBold(True)
        self.headline.setFont(f)
        self.headline.setWordWrap(True)
        top.addWidget(self.pill)
        top.addSpacing(10)
        top.addWidget(self.headline, 1)
        lay.addLayout(top)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        lay.addWidget(self.sub)
        self.detail = QLabel("")
        f2 = self.detail.font()
        f2.setPointSizeF(f2.pointSizeF() * 1.25)
        self.detail.setFont(f2)
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        self.strip = AttemptStrip()
        lay.addWidget(self.strip)
        self.rest = QProgressBar()
        self.rest.setTextVisible(False)
        self.rest.setMaximumHeight(8)
        self.rest.hide()
        lay.addWidget(self.rest)
        self.overall = QProgressBar()
        self.overall.setFormat("%v of %m")
        self.overall.hide()
        lay.addWidget(self.overall)
        feed_lbl = QLabel("<b>Results</b> (newest first)")
        lay.addWidget(feed_lbl)
        self.feed = QListWidget()
        self.feed.setAlternatingRowColors(True)
        f3 = self.feed.font()
        f3.setPointSizeF(f3.pointSizeF() * 1.1)
        self.feed.setFont(f3)
        lay.addWidget(self.feed, 1)
        self.tally = QLabel("")
        lay.addWidget(self.tally)
        self.n_ok = self.n_fail = 0
        self.phase = None
        self.set_phase("idle")

    def set_phase(self, phase):
        if phase == self.phase:
            return
        self.phase = phase
        text, col = PHASES.get(phase, (phase.upper(), "#888780"))
        self.pill.setText(text)
        self.pill.setStyleSheet(f"background:{col};color:white;font-weight:bold;border-radius:10px;padding:4px 10px")
        self.setStyleSheet(f"#activity{{border:2px solid {col};border-left:8px solid {col};border-radius:6px}}")

    # ---- engine events
    def on_activity(self, ev):
        self.run_phase = ev["phase"]
        self.set_phase(ev["phase"])
        self.headline.setText(ev["headline"])
        self.sub.setText(ev.get("sub", ""))
        if ev["phase"] in ("done", "stopped", "interlock", "idle"):
            self.detail.setText("")
            self.strip.clear()
        if ev.get("total"):
            self.overall.setMaximum(ev["total"])
            self.overall.setValue(ev["done"] or 0)
            self.overall.setFormat({"survey": "%v of up to %m tracks surveyed", "reread": "Plan step %v of %m"}
                                   .get(ev["phase"], "%v of %m done"))
            self.overall.show()
        elif ev["phase"] in ("survey", "reread"):
            self.overall.hide()

    def on_head(self, ev):
        if ev.get("direction") is None:
            return
        rp = getattr(self, "run_phase", "idle")
        self.set_phase("position" if ev.get("phase") == "position" else rp if rp in ("survey", "reread") else rp)
        if ev.get("detail"):
            self.detail.setText(ev["detail"])
        if ev.get("strip"):
            self.strip.set(ev["strip"], ev["region_pos"], ev["region_addrs"], ev["pos"])
        elif rp == "survey":
            self.strip.clear()
        self.rest.hide()

    def on_detail(self, text):
        self.set_phase("decode")
        self.detail.setText(text)

    def on_rest(self, ev):
        left = ev.get("seconds_left", 0)
        if left > 0:
            self.set_phase("rest")
            self.detail.setText(f"Resting {left:.0f} s - {ev.get('why', '')}")
            self.rest.setMaximum(int(ev.get("of", left) * 10) or 1)
            self.rest.setValue(int(left * 10))
            self.rest.show()
        else:
            self.rest.hide()
            self.set_phase(getattr(self, "run_phase", "idle"))

    def on_results(self, items):
        for it in items:
            if it["kind"] == "track":
                icon, col = "▸", None
            elif it["ok"]:
                icon, col = "✔", QColor("#639922")
                self.n_ok += 1
            else:
                icon, col = "✖", QColor("#E24B4A")
                self.n_fail += 1
            li = QListWidgetItem(f"{icon}  {it['text']}")
            if col:
                li.setForeground(col)
            self.feed.insertItem(0, li)
        while self.feed.count() > 2000:
            self.feed.takeItem(self.feed.count() - 1)
        if self.n_ok or self.n_fail:
            self.tally.setText(f"This session: <span style='color:#639922'>✔ {self.n_ok:,} recovered by re-reads</span>"
                               f" &nbsp; <span style='color:#E24B4A'>✖ {self.n_fail:,} attempts still failing"
                               f"</span>")
        if items and items[0]["kind"] == "block":
            ok = sum(1 for i in items if i["ok"])
            self.set_phase(getattr(self, "run_phase", "idle"))
            self.detail.setText(f"Attempt finished: {ok} of {len(items)} damaged blocks recovered" +
                                (", the rest still failing" if ok < len(items) else ""))


class ManualPanel(QFrame):
    """Manual tape control: slow jogs (e.g. to take up slack after a slip safety stop) and Retry."""

    def __init__(self, conn, run_action, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton
        self.conn, self.run_action = conn, run_action
        self.setObjectName("manual")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        self.title = QLabel("<b>Manual tape control</b>")
        lay.addWidget(self.title)
        self.msg = QLabel("")
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)
        row = QHBoxLayout()
        self.rev = QPushButton("◀  Jog reverse")
        self.fwd = QPushButton("Jog forward  ▶")
        self.length = QComboBox()
        for label, sec in (("0.25 s", 0.25), ("0.5 s", 0.5), ("1 s", 1.0), ("2 s", 2.0)):
            self.length.addItem(label, sec)
        self.length.setCurrentIndex(1)
        self.rev.clicked.connect(lambda: self.jog("reverse"))
        self.fwd.clicked.connect(lambda: self.jog("forward"))
        row.addWidget(self.rev)
        row.addWidget(self.length)
        row.addWidget(self.fwd)
        row.addStretch(1)
        self.pos_lbl = QLabel("")
        row.addWidget(self.pos_lbl)
        lay.addLayout(row)
        self.speed_lbl = QLabel("")
        lay.addWidget(self.speed_lbl)
        row2 = QHBoxLayout()
        self.retry_btn = QPushButton("Retry")
        self.rezero = QCheckBox("Re-zero the position counter at BOT first")
        self.rezero.setChecked(True)
        self.retry_btn.clicked.connect(lambda: self.run_action("retry", rezero=self.rezero.isChecked()))
        row2.addWidget(self.retry_btn)
        row2.addWidget(self.rezero)
        row2.addStretch(1)
        lay.addLayout(row2)
        self.caps, self.busy, self.summary = {}, False, {}
        self.update_state()

    def jog(self, direction):
        self.run_action("jog", direction=direction, seconds=self.length.currentData())

    def set_position(self, pos):
        self.pos_lbl.setText(f"counter {pos:,.0f}")

    def update_state(self, summary=None, busy=None):
        if summary is not None:
            self.summary = summary
            self.caps = summary.get("capabilities") or {}
        if busy is not None:
            self.busy = busy
        s = self.summary
        can_jog = bool(self.caps.get("jog")) and bool(s.get("has_cartridge")) and not self.busy
        for b in (self.rev, self.fwd, self.length):
            b.setEnabled(can_jog)
        self.speed_lbl.setText(
            "" if not self.caps else
            "Slow jog, about a third of read speed, at most 2 s per press." if self.caps.get("slow_jog") else
            ("Jog runs at normal tape speed on this drive (slow jog not available yet), so keep presses short."
             if self.caps.get("jog") else "Manual jog is not available on this drive."))
        what = {"survey": "survey", "run_plan": "re-reads"}.get(s.get("interrupted"))
        self.retry_btn.setText(f"Retry the {what}" if what else "Retry")
        self.retry_btn.setEnabled(bool(what) and not self.busy)
        self.rezero.setEnabled(bool(what) and not self.busy)
        if s.get("slip_lock"):
            self.msg.setText("<span style='color:#E24B4A'><b>Tape-slip safety stop.</b></span> The tape is "
                             "probably loose in the cartridge. Automatic reading is locked. Take up the slack with "
                             "short jogs (watch the reels through the cartridge window), then press <b>Retry</b>.")
            self.setStyleSheet("#manual{border:2px solid #E24B4A;border-radius:6px}")
        elif what:
            self.msg.setText(f"The {what} was interrupted. Press <b>Retry</b> to continue.")
            self.setStyleSheet("#manual{border:1px solid #BA7517;border-radius:6px}")
        else:
            self.msg.setText("For taking up slack or nudging the tape. The flux capture runs during every jog.")
            self.setStyleSheet("#manual{border:1px solid palette(mid);border-radius:6px}")
