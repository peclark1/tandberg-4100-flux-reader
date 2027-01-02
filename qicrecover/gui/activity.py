"""Live card (what the engine is doing right now, the current attempt, block results) and the manual tape
control body."""
from __future__ import annotations

import html

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QListWidget, QListWidgetItem, QProgressBar,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import theme as T
from .widgets import Badge, Card, button, label


class AttemptStrip(QWidget):
    """Run-up -> damaged blocks -> run-out, with the head moving through it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.strip = None
        self.region = self.addrs = self.pos = None
        self.setFixedHeight(56)
        self.hide()

    def set(self, strip, region_pos, addrs, pos):
        self.strip, self.region, self.addrs, self.pos = strip, region_pos, addrs, pos
        self.show()
        self.update()

    def clear(self):
        self.strip = None
        self.hide()

    def paintEvent(self, _):
        if not self.strip:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        a, b = self.strip
        w = self.width() - 4

        def x(pos):  # left = start of the run-up, whatever the direction of travel
            f = (pos - a) / (b - a) if b != a else 0
            return 2 + max(0.0, min(1.0, f)) * w

        y, h = 20, 12
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.TRACK))
        p.drawRoundedRect(QRectF(2, y, w, h), 6, 6)
        r0, r1 = sorted((x(self.region[0]), x(self.region[1])))
        p.setBrush(QColor(T.BAD))
        p.drawRoundedRect(QRectF(r0, y, max(4.0, r1 - r0), h), 3, 3)
        p.setFont(T.font(11))
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(2, 0, 120, 16), Qt.AlignLeft | Qt.AlignVCenter, "run-up")
        p.drawText(QRectF((r0 + r1) / 2 - 120, 0, 240, 16), Qt.AlignHCenter | Qt.AlignVCenter,
                   f"blocks {self.addrs[0]:,}–{self.addrs[1]:,}")
        p.drawText(QRectF(w - 118, 0, 120, 16), Qt.AlignRight | Qt.AlignVCenter, "run-out")
        p.drawText(QRectF(2, y + h + 4, w, 16), Qt.AlignHCenter | Qt.AlignVCenter, "direction of travel  →")
        if self.pos is not None:
            hx = x(self.pos)
            p.setPen(QPen(QColor(T.TEXT), 2))
            p.drawLine(QPointF(hx, y - 4), QPointF(hx, y + h + 4))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.TEXT))
            p.drawPolygon(QPolygonF([QPointF(hx - 5, y - 11), QPointF(hx + 5, y - 11), QPointF(hx, y - 4)]))


class ActivityPanel(Card):
    """The live card."""

    def __init__(self, parent=None):
        super().__init__(parent, spacing=6)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.badge = Badge()
        self.badge.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.sub = label("", "muted", wrap=True)
        top.addWidget(self.badge, 0, Qt.AlignTop)
        top.addWidget(self.sub, 1)
        top.addStretch(0)
        self.lay.addLayout(top)
        self.headline = label("Idle", "headline", wrap=True)
        self.lay.addWidget(self.headline)
        self.detail = label("", "detail", wrap=True, rich=True)
        self.lay.addWidget(self.detail)
        self.guide = label("", "body", wrap=True, rich=True)
        self.lay.addWidget(self.guide)
        self.lay.addSpacing(4)
        self.strip = AttemptStrip()
        self.lay.addWidget(self.strip)
        self.rest = QProgressBar()
        self.rest.setObjectName("rest")
        self.rest.setTextVisible(False)
        self.rest.hide()
        self.lay.addWidget(self.rest)
        self.feed_title = label("RESULTS · NEWEST FIRST", "eyebrow")
        self.lay.addSpacing(6)
        self.lay.addWidget(self.feed_title)
        self.feed = QListWidget()
        self.feed.setObjectName("feed")
        self.feed.setSpacing(1)
        self.feed.setFocusPolicy(Qt.NoFocus)
        self.feed.setSelectionMode(QListWidget.NoSelection)
        self.feed.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.feed.setMinimumHeight(160)
        self.lay.addWidget(self.feed, 1)
        self.tally = label("", "muted", rich=True)
        self.lay.addWidget(self.tally)
        self.filler = QWidget()                     # takes the spare height while there is no feed
        self.filler.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.lay.addWidget(self.filler, 1)
        self.n_ok = self.n_fail = 0
        self.n_reads = 0
        self.phase = None
        self.run_phase = "idle"
        self.set_phase("idle")
        self._show_feed()

    def _show_feed(self):
        on = self.feed.count() > 0
        self.feed_title.setVisible(on)
        self.feed.setVisible(on)
        self.filler.setVisible(not on)
        self.tally.setVisible(on and (self.n_ok + self.n_fail) > 0)

    def set_phase(self, phase):
        self.phase = phase
        self.badge.set_phase(phase)

    def show_ready(self, headline, sub, guide_html):
        """Idle guidance for the current step: what happens next."""
        self.run_phase = "ready"
        self.set_phase("ready")
        self.headline.setText(headline)
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))
        self.detail.setText("")
        self.detail.hide()
        self.guide.setText(guide_html)
        self.guide.show()
        self.strip.clear()
        self.rest.hide()

    # ---- engine events
    def on_activity(self, ev):
        self.run_phase = ev["phase"]
        self.set_phase(ev["phase"])
        self.headline.setText(ev["headline"])
        self.guide.hide()
        self.detail.show()
        if ev["phase"] in ("stopped", "interlock", "paused"):
            # the explanation matters here: show it as body text, not as the small line by the badge
            self.sub.hide()
            col = T.BAD_FG if ev["phase"] == "interlock" else T.BODY
            self.detail.setText(f"<span style='color:{col}'>{html.escape(ev.get('sub', ''))}</span>")
            self.strip.clear()
            return
        self.sub.setText(ev.get("sub", ""))
        self.sub.setVisible(bool(ev.get("sub")))
        if ev["phase"] in ("done", "idle"):
            self.detail.setText("")
            self.strip.clear()

    def on_head(self, ev):
        if ev.get("direction") is None:
            return
        rp = self.run_phase
        self.set_phase("position" if ev.get("phase") == "position" else rp)
        self.guide.hide()
        self.detail.show()
        if ev.get("detail"):
            self.detail.setText(html.escape(ev["detail"]))
        if ev.get("strip"):
            self.strip.set(ev["strip"], ev["region_pos"], ev["region_addrs"], ev["pos"])
        elif rp == "survey":
            self.strip.clear()
        self.rest.hide()

    def on_detail(self, text):
        self.set_phase("decode")
        self.detail.setText(html.escape(text))

    def on_rest(self, ev):
        left = ev.get("seconds_left", 0)
        if left > 0:
            self.set_phase("rest")
            self.detail.show()
            self.detail.setText(f"Resting {left:.0f} s <span style='color:{T.MUTED}'>· "
                                f"{html.escape(ev.get('why', ''))}</span>")
            self.rest.setMaximum(int(ev.get("of", left) * 10) or 1)
            self.rest.setValue(int(left * 10))
            self.rest.show()
        else:
            self.rest.hide()
            self.set_phase(self.run_phase)

    def _row(self, icon, icol, col1, text, tcol=T.BODY):
        w = label(f"<span style='color:{icol};font-weight:700'>{icon}</span>&nbsp;&nbsp;&nbsp;"
                  f"<span style=\"font-family:{T.MONO_CSS};color:{T.TEXT}\">{html.escape(col1)}</span>"
                  f"&nbsp;&nbsp;&nbsp;<span style='color:{tcol}'>{html.escape(text)}</span>", rich=True)
        w.setStyleSheet(f"background:{T.ROW};border-radius:6px;padding:6px 8px;font-size:13px")
        return w

    FEED_MAX = 300

    def on_results(self, items, counts=None):
        # 2026-12-29: a whole-track re-read sent one item per damaged block (tens of thousands with a stray block
        # number on the track); building a row widget for each, then trimming to 300, froze the window for
        # minutes. Count them all, draw only the newest FEED_MAX.
        blocks = [it for it in items if it["kind"] == "block"]
        ok_n, fail_n = counts or (sum(1 for it in blocks if it["ok"]), sum(1 for it in blocks if not it["ok"]))
        self.n_ok += ok_n
        self.n_fail += fail_n
        self.feed.setUpdatesEnabled(False)
        for it in items[-self.FEED_MAX:]:
            if it["kind"] == "track":
                rest = it["text"].split(": ", 1)[-1]
                w = self._row("▸", T.MUTED, f"track {it['track']}", rest)
            elif it["ok"]:
                off = f" · offset {it['offset']:+d}" if it.get("offset") else ""
                w = self._row("✓", T.GOOD_FG, f"{it['addr']:,}",
                              f"recovered on try {it['attempt']}{off} · {it.get('how', '')}")
            else:
                off = f" · offset {it['offset']:+d}" if it.get("offset") else ""
                w = self._row("✕", T.BAD, f"{it['addr']:,}",
                              f"{it.get('missing', '?')} of {it.get('total', 512)} bytes still failing · "
                              f"try {it['attempt']}{off}" + (f" · {it['note']}" if it.get("note") else ""))
            li = QListWidgetItem()
            li.setSizeHint(w.sizeHint())
            self.feed.insertItem(0, li)
            self.feed.setItemWidget(li, w)
        if blocks:
            # one header per re-read, above its blocks (newest first): what was read, when, and how it went
            import time as _t
            self.n_reads += 1
            what = self.headline.text() or "Re-read"
            col = T.OK_FG if fail_n == 0 else (T.SELECT if ok_n else T.BAD_FG)
            h = label(f"<b style='color:{T.TEXT}'>#{self.n_reads}</b>&nbsp; {html.escape(what)} "
                      f"<span style='color:{T.MUTED}'>· {_t.strftime('%H:%M')}</span><br>"
                      f"<span style='color:{col};font-weight:600'>{ok_n:,} of {ok_n + fail_n:,} recovered</span>",
                      rich=True)
            h.setStyleSheet(f"background:transparent;border-top:1px solid {T.TRACK};padding:8px 2px 4px 2px;"
                            "font-size:13px")
            li = QListWidgetItem()
            li.setSizeHint(h.sizeHint())
            self.feed.insertItem(0, li)
            self.feed.setItemWidget(li, h)
        while self.feed.count() > self.FEED_MAX:
            self.feed.takeItem(self.feed.count() - 1)
        self.feed.setUpdatesEnabled(True)
        if self.n_ok or self.n_fail:
            self.tally.setText(f"This session: <span style='color:{T.OK_FG}'>{self.n_ok:,} recovered by "
                               f"re-reads</span> · <span style='color:{T.BAD_FG}'>{self.n_fail:,} attempts still "
                               "failing</span>")
        if blocks:
            self.set_phase(self.run_phase)
            self.detail.setText(f"Attempt finished: {ok_n:,} of {ok_n + fail_n:,} damaged blocks recovered" +
                                (", the rest still failing" if fail_n else ""))
        self._show_feed()


class ManualPanel(QWidget):
    """Manual tape control: slow jogs (e.g. to take up slack after a slip safety stop) and Retry."""

    def __init__(self, conn, run_action, parent=None):
        super().__init__(parent)
        self.conn, self.run_action = conn, run_action
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.msg = label("", "body", wrap=True, rich=True)
        lay.addWidget(self.msg)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.rev = button("◀  Jog reverse", lambda: self.jog("reverse"))
        self.fwd = button("Jog forward  ▶", lambda: self.jog("forward"))
        self.length = QComboBox()
        for text, sec in (("0.25 s", 0.25), ("0.5 s", 0.5), ("1 s", 1.0), ("2 s", 2.0)):
            self.length.addItem(text, sec)
        self.length.setCurrentIndex(1)
        row.addWidget(self.rev)
        row.addWidget(self.length)
        row.addWidget(self.fwd)
        row.addStretch(1)
        lay.addLayout(row)
        self.pos_lbl = label("", "muted")
        self.speed_lbl = label("", "muted", wrap=True)
        lay.addWidget(self.speed_lbl)
        lay.addWidget(self.pos_lbl)
        row2 = QHBoxLayout()
        self.retry_btn = button("Retry", lambda: self.run_action("retry", rezero=self.rezero.isChecked()))
        self.rezero = QCheckBox("Re-zero the counter at BOT first")
        self.rezero.setToolTip("Winds back to BOT before resuming. Needed after a tape slip (the counter no longer "
                               "matches the tape); not after other safety stops, where it only adds tape wear.")
        self.rezero.setChecked(False)
        self._was_locked = None
        row2.addWidget(self.retry_btn)
        row2.addWidget(self.rezero)
        row2.addStretch(1)
        lay.addLayout(row2)
        self.caps, self.busy, self.summary = {}, False, {}
        self.update_state()

    def jog(self, direction):
        self.run_action("jog", direction=direction, seconds=self.length.currentData())

    def set_position(self, pos):
        self.pos_lbl.setText(f"Position counter: {pos:,.0f}")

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
        locked = bool(s.get("slip_lock"))
        if locked != self._was_locked:            # default follows the kind of stop; the user can still change it
            self.rezero.setChecked(locked)
            self._was_locked = locked
        self.retry_btn.setText(f"Retry the {what}" if what else "Clear the safety stop" if locked else "Retry")
        self.retry_btn.setEnabled((bool(what) or locked) and not self.busy)
        self.rezero.setEnabled((bool(what) or locked) and not self.busy)
        if s.get("slip_lock"):
            self.msg.setText(f"<b style='color:{T.BAD_FG}'>Tape-slip safety stop.</b> The tape is probably loose "
                             "in the cartridge, so automatic reading is locked. Take up the slack with short jogs "
                             "(watch the reels through the cartridge window), then press <b>Retry</b>.")
        elif what:
            self.msg.setText(f"The {what} was interrupted. Press <b>Retry</b> to continue.")
        else:
            self.msg.setText("For taking up slack or nudging the tape. The flux capture runs during every jog.")


class NowBar(QWidget):
    """One line across the top while the engine works: what it is doing, and how far it has got (decode
    percentage, or the head's way along the track), so it is always in view however long the side bar is."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("nowbar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"QWidget#nowbar{{background:{T.RAISED};border-bottom:1px solid {T.TRACK}}}")
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 8, 20, 8)
        row.setSpacing(12)
        self.badge = Badge()
        self.badge.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        row.addWidget(self.badge, 0, Qt.AlignVCenter)
        self.headline = label("", rich=True)
        self.headline.setStyleSheet(f"color:{T.TEXT};font-size:14px;font-weight:600")
        row.addWidget(self.headline, 0)
        self.detail = label("", rich=True)
        self.detail.setStyleSheet(f"color:{T.BODY};font-size:13px")
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.detail, 1)
        self.pct = label("")
        self.pct.setStyleSheet(f"color:{T.TEXT};font-size:15px;font-weight:700")
        row.addWidget(self.pct, 0, Qt.AlignVCenter)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setFixedWidth(260)
        row.addWidget(self.bar, 0, Qt.AlignVCenter)
        self.run_phase = "idle"
        self.hide()

    def _progress(self, frac, text=None):
        if frac is None:
            self.bar.hide()
            self.pct.setText("")
            return
        frac = max(0.0, min(1.0, frac))
        self.bar.setObjectName("")
        self.bar.setStyle(self.bar.style())
        self.bar.setValue(int(frac * 1000))
        self.bar.show()
        self.pct.setText(text if text is not None else f"{frac * 100:.0f} %")

    def on_activity(self, ev):
        self.run_phase = ev["phase"]
        self.badge.set_phase(ev["phase"])
        self.headline.setText(html.escape(ev.get("headline", "")))
        self.detail.setText(html.escape(ev.get("sub", "")))
        done, total = ev.get("done"), ev.get("total")
        self._progress(None)
        if done is not None and total:
            self.pct.setText(f"{done} of {total}")

    def on_head(self, ev, track_length=None):
        if ev.get("direction") is None:
            return
        self.badge.set_phase("position" if ev.get("phase") == "position" else self.run_phase)
        if ev.get("detail"):
            self.detail.setText(html.escape(ev["detail"]))
        if track_length:
            f = (ev["pos"] + 120) / (track_length + 120)
            self._progress(f if ev["direction"] == "forward" else 1 - f, f"{max(0, min(1, f)) * 100:.0f} % along")

    def on_detail(self, text):
        import re
        self.badge.set_phase("decode")
        self.detail.setText(html.escape(text))
        m = re.search(r"(\d+)\s*%", text)
        self._progress(int(m.group(1)) / 100 if m else None)

    def on_rest(self, ev):
        left = ev.get("seconds_left", 0)
        if left > 0:
            self.badge.set_phase("rest")
            self.detail.setText(f"Resting · {html.escape(ev.get('why', ''))}")
            of = ev.get("of", left) or left
            self._progress(1 - left / of, f"{left:.0f} s")
        else:
            self.badge.set_phase(self.run_phase)
