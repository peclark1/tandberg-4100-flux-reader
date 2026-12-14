"""Manual recovery card: work on one damaged region by hand - measure head alignment on the good tape before
it, then re-read it with chosen direction, head offset and number of passes."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from ..drive import offset_choices, offset_label
from . import theme as T
from .widgets import Card, button, label, set_kind


class OffsetChart(QWidget):
    """Median timing quality per head offset, as bars. The chosen offset is drawn light; offsets not yet
    measured are dashed outlines; the one being measured is outlined in yellow."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.offsets = [-2, -1, 0, 1, 2]
        self.values = {}
        self.best = None
        self.measuring = None
        self.setFixedHeight(104)

    def reset(self, offsets):
        self.offsets, self.values, self.best, self.measuring = list(offsets), {}, None, None
        self.update()

    def set_point(self, offset, median):
        self.values[offset] = median
        self.measuring = None
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n = len(self.offsets)
        if not n:
            return
        w, h = self.width(), self.height()
        top, bottom = 18, 22
        vals = [v for v in self.values.values() if v is not None]
        vmax = max(45.0, (max(vals) + 5) if vals else 45.0)
        slot = w / n
        bw = min(46.0, slot * 0.6)
        base = h - bottom
        p.setPen(QPen(QColor(T.LINE), 1))
        p.drawLine(0, base, w, base)
        for i, o in enumerate(self.offsets):
            cx = slot * (i + 0.5)
            v = self.values.get(o)
            if v is not None:
                bh = max(2.0, (base - top) * v / vmax)
                r = QRectF(cx - bw / 2, base - bh, bw, bh)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(T.TEXT if o == self.best else "#5B6270"))
                p.drawRoundedRect(r, 3, 3)
                p.setPen(QColor(T.TEXT if o == self.best else T.BODY))
                p.setFont(T.font(11, 600 if o == self.best else 400, mono=True))
                p.drawText(QRectF(cx - 40, r.top() - 16, 80, 14), Qt.AlignCenter, f"{v:.0f}")
            else:
                r = QRectF(cx - bw / 2, top + 10, bw, base - top - 10)
                col = QColor(T.SELECT if o == self.measuring else "#3A404B")
                p.setPen(QPen(col, 1.5 if o == self.measuring else 1, Qt.DashLine))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r, 3, 3)
            p.setPen(QColor(T.TEXT if o == self.best else T.MUTED))
            p.setFont(T.font(12, 600 if o == self.best else 400))
            lab = "0" if o == 0 else f"{o:+d}"
            p.drawText(QRectF(cx - 40, base + 4, 80, 16), Qt.AlignCenter, lab)


class RecoveryCard(Card):
    closed = Signal()

    def __init__(self, run_action, conn, parent=None):
        super().__init__(parent, spacing=8)
        self.run_action, self.conn = run_action, conn
        self.region = None
        self.caps = {}
        self.busy = False
        self.running = None
        self.alignment = None
        self.step_name = ""
        top = QHBoxLayout()
        self.eyebrow = label("MANUAL RECOVERY", "eyebrow")
        top.addWidget(self.eyebrow)
        top.addStretch(1)
        self.close_btn = button("✕  Close", self.closed.emit, name="small")
        top.addWidget(self.close_btn)
        self.lay.addLayout(top)
        self.title = label("", "h2")
        self.lay.addWidget(self.title)
        self.info = label("", "body", wrap=True, rich=True)
        self.lay.addWidget(self.info)

        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        bl.addSpacing(4)
        bl.addWidget(label("Head alignment", "h3"))
        self.align_note = label("", "muted", wrap=True)
        bl.addWidget(self.align_note)
        self.chart = OffsetChart()
        bl.addWidget(self.chart)
        self.align_result = label("", "body", wrap=True, rich=True)
        bl.addWidget(self.align_result)
        self.align_btn = button("Measure alignment", self.do_align)
        bl.addWidget(self.align_btn)

        bl.addSpacing(4)
        bl.addWidget(label("Re-read", "h3"))
        self.direction = QComboBox()
        for text, val in (("Track direction", "auto"), ("Forward", "forward"), ("Reverse", "reverse")):
            self.direction.addItem(text, val)
        self.offset = QComboBox()
        self.passes = QSpinBox()
        self.passes.setRange(1, 5)
        self.passes.valueChanged.connect(self.update_budget_note)
        self.alternate = QCheckBox("Alternate direction")
        self.alternate.setChecked(True)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.addWidget(label("Direction", "muted"), 0, 0)
        grid.addWidget(label("Head offset", "muted"), 0, 1)
        grid.addWidget(self.direction, 1, 0)
        grid.addWidget(self.offset, 1, 1)
        bl.addLayout(grid)
        prow = QHBoxLayout()
        prow.addWidget(label("Passes", "body"))
        self.passes.setFixedWidth(72)
        prow.addWidget(self.passes)
        prow.addSpacing(12)
        prow.addWidget(self.alternate)
        prow.addStretch(1)
        bl.addLayout(prow)
        self.budget_note = label("", "muted", wrap=True, rich=True)
        bl.addWidget(self.budget_note)
        self.reread_btn = button("Re-read region", self.do_reread, kind="primary")
        bl.addWidget(self.reread_btn)
        self.lay.addWidget(self.body)

    # ---- state
    def set_caps(self, caps):
        self.caps = caps or {}
        offs = offset_choices(self.caps)
        n = len(offs) - 1
        if [self.offset.itemData(i) for i in range(self.offset.count())] != offs:
            cur = self.offset.currentData()
            self.offset.clear()
            for o in offs:
                self.offset.addItem(offset_label(o, self.caps), o)
            self.offset.setCurrentIndex(max(0, self.offset.findData(cur if cur is not None else 0)))
            self.chart.reset(offs)
        can = n > 0
        self.chart.setVisible(can)
        self.align_btn.setVisible(can)
        self.align_note.setText(
            "Compares timing quality on good tape just before the damage at each head offset. The damaged "
            "blocks are not read." if can else
            "This drive cannot offset the head yet, so re-reads use the track centre.")
        self.refresh()

    def set_region(self, r, alignment=None):
        new = self.region is None or r is None or r.get("track") != self.region.get("track") or \
            r.get("first_addr") > self.region.get("last_addr") or r.get("last_addr") < self.region.get("first_addr")
        self.region = r
        if new:
            self.alignment = None
            self.chart.reset(self.chart.offsets)
            self.align_result.setText("")
        if alignment:
            self.set_alignment(alignment)
        self.refresh()

    def set_alignment(self, res):
        self.alignment = res
        offs = res.get("offsets", {})
        for k, v in offs.items():
            self.chart.values[int(k)] = v.get("median")
        best = res.get("best")
        self.chart.best = best
        self.chart.measuring = None
        self.chart.update()
        if best is None:
            self.align_result.setText("Not enough good blocks were measured to choose an offset.")
        else:
            lab = "the track centre" if best == 0 else f"head offset <b>{best:+d}</b>"
            pl, ed = res.get("plateau") or [], res.get("edges") or {}
            why = ""
            if pl and len(pl) > 1:
                why = f" (middle of {pl[0]:+d}…{pl[-1]:+d}, which all read equally well"
                why += ")" if ed.get("low") and ed.get("high") else \
                    "; no fall-off reached on " + ("either side" if not (ed.get("low") or ed.get("high")) else
                                                   ("the − side" if not ed.get("low") else "the + side")) + ")"
            self.align_result.setText(f"<span style='color:{T.OK_FG}'>✓</span> Best: {lab}{why}" +
                                      ("" if res.get("complete", True) else " (sweep incomplete)") +
                                      ". The re-read below uses it.")
            i = self.offset.findData(best)
            if i >= 0:
                self.offset.setCurrentIndex(i)
                self.offset.setItemText(i, ("0" if best == 0 else f"{best:+d}") + "  · best measured")

    def on_point(self, ev):
        self.chart.set_point(int(ev["offset"]), ev.get("median"))

    def set_busy(self, busy, running=None):
        self.busy, self.running = busy, running
        self.refresh()

    def refresh(self):
        r = self.region
        self.body.setVisible(r is not None)
        if r is None:
            self.title.setText("Region recovered")
            self.info.setText(f"<span style='color:{T.OK_FG}'>✓</span> No damaged blocks left in this stretch. "
                              "Pick another region on the map, or close.")
        else:
            self.title.setText(f"Region {r['id']}")
            self.info.setText(f"Track {r['track']} · blocks {r['first_addr']:,}–{r['last_addr']:,} · "
                              f"<b style='color:{T.BAD_FG}'>{r['unrecovered']}</b> of {r['blocks']} still bad<br>"
                              f"<span style='color:{T.MUTED}'>Attempts {r['passes']} of {r['budget']} · "
                              f"passed over {r.get('wear', 0)}×</span>")
        mine = self.running in ("measure_alignment", "manual_reread")
        idle = not self.busy
        has = r is not None and r.get("unrecovered", 0) > 0
        if mine and self.running == "measure_alignment":
            self.align_btn.setText("Pause after this pass")
            self.align_btn.setEnabled(True)
        else:
            self.align_btn.setText("Measure again" if self.alignment else "Measure alignment")
            self.align_btn.setEnabled(idle and r is not None)
        if mine and self.running == "manual_reread":
            self.reread_btn.setText("Pause after this pass")
            self.reread_btn.setEnabled(True)
            set_kind(self.reread_btn, None)
        else:
            self.reread_btn.setText("Re-read region")
            self.reread_btn.setEnabled(idle and has)
            set_kind(self.reread_btn, "primary")
        for wdg in (self.direction, self.offset, self.passes, self.alternate, self.close_btn):
            wdg.setEnabled(idle)
        self.update_budget_note()

    def update_budget_note(self):
        r = self.region
        if r is None:
            self.budget_note.setText("")
            return
        left = r["budget"] - r["passes"]
        n = self.passes.value()
        if n <= left:
            self.budget_note.setText(f"Uses {n} of the {left} re-read attempt{'s' if left != 1 else ''} left in "
                                     "this region's wear budget.")
        else:
            self.budget_note.setText(f"<span style='color:{T.SELECT}'>Goes over this region's wear budget "
                                     f"({max(0, left)} left)</span>. You will be asked to confirm.")

    # ---- actions
    def do_align(self):
        if self.running == "measure_alignment":
            self.conn.call("pause")
            self.align_btn.setText("Pausing after this pass...")
            self.align_btn.setEnabled(False)
            return
        if self.region is None:
            return
        self.chart.reset(self.chart.offsets)
        self.chart.measuring = 0
        self.alignment = None
        self.align_result.setText("")
        self.run_action("measure_alignment", region=self.region["id"])

    def do_reread(self):
        if self.running == "manual_reread":
            self.conn.call("pause")
            self.reread_btn.setText("Pausing after this pass...")
            self.reread_btn.setEnabled(False)
            return
        r = self.region
        if r is None:
            return
        n = self.passes.value()
        over = r["passes"] + n > r["budget"]
        if over:
            from PySide6.QtWidgets import QMessageBox
            q = QMessageBox.question(
                self, "Over the wear budget",
                f"Region {r['id']} has used {r['passes']} of its {r['budget']} re-read attempts, and the tape has "
                f"passed over it {r.get('wear', 0)} times.\n\n{n} more pass{'es' if n != 1 else ''} will add wear "
                "to this part of the tape. Continue?")
            if q != QMessageBox.Yes:
                return
        self.run_action("manual_reread", region=r["id"], direction=self.direction.currentData(),
                        offset=self.offset.currentData() or 0, passes=n, alternate=self.alternate.isChecked(),
                        confirm_over_budget=over)
