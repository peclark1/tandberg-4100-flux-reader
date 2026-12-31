"""Manual recovery card: work on one damaged region, or one whole track, by hand - measure head alignment on the
good tape before a region, re-read it with a chosen head offset and number of passes, see what it would cost the
tape before starting and what it did after. Reads are always in the track's own direction: neither drive reads a
track against the direction it was written in (2026-12-28, SLR5: 0 blocks)."""
from __future__ import annotations
import html

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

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
        self.track = None             # whole-track mode: {"track", "regions", "bad", "passes", "budget_left"}
        self.last = None              # result of the last read made from this card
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
        self.align_box = QWidget()
        al = QVBoxLayout(self.align_box)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(8)
        bl.addWidget(self.align_box)
        bl = al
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

        bl = self.body.layout()
        bl.addSpacing(4)
        self.read_hdr = label("Re-read", "h3")
        bl.addWidget(self.read_hdr)
        self.offset = QComboBox()
        self.passes = QSpinBox()
        self.passes.setRange(1, 5)
        self.passes.valueChanged.connect(self.on_passes)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.addWidget(label("Head offset", "muted"), 0, 0)
        grid.addWidget(label("Passes", "muted"), 0, 1)
        grid.addWidget(self.offset, 1, 0)
        grid.addWidget(self.passes, 1, 1)
        bl.addLayout(grid)
        self.cost = label("", "body", wrap=True, rich=True)
        bl.addWidget(self.cost)
        self.budget_note = label("", "muted", wrap=True, rich=True)
        bl.addWidget(self.budget_note)
        self.reread_btn = button("Re-read region", self.do_reread, kind="primary")
        bl.addWidget(self.reread_btn)
        self.result = label("", "body", wrap=True, rich=True)
        self.result.hide()
        bl.addWidget(self.result)
        self.hist_title = label("MANUAL READS THIS SESSION · NEWEST FIRST", "eyebrow")
        self.hist = label("", "body", wrap=True, rich=True)
        self.hist_title.hide()
        self.hist.hide()
        bl.addSpacing(4)
        bl.addWidget(self.hist_title)
        bl.addWidget(self.hist)
        self.history = []
        self.pending_what = ""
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

    def set_track(self, info):
        """Whole-track mode."""
        if self.track is None or info is None or info["track"] != self.track["track"]:
            self.last = None
        self.track, self.region = info, None
        self.refresh()

    def set_region(self, r, alignment=None):
        if self.track is not None:
            self.track, self.last = None, None
        new = self.region is None or r is None or r.get("track") != self.region.get("track") or \
            r.get("first_addr") > self.region.get("last_addr") or r.get("last_addr") < self.region.get("first_addr")
        self.region = r
        if new:
            self.alignment = None
            self.last = None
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
        r, tr = self.region, self.track
        self.body.setVisible(r is not None or tr is not None)
        self.align_box.setVisible(tr is None)
        if tr is not None and "span" in tr:
            self.eyebrow.setText("MANUAL · REGIONS TOGETHER")
            self.title.setText(f"{tr['regions']} region{'s' if tr['regions'] != 1 else ''} on track {tr['track']}" if tr["span"] else
                               f"Track {tr['track']}: those regions are recovered")
            self.info.setText(f"Blocks {tr['first']:,}–{tr['last']:,} · <b style='color:{T.BAD_FG}'>{tr['bad']:,}"
                              f"</b> blocks still bad<br><span style='color:{T.MUTED}'>One pass from a run-up "
                              "before the first to past the last, in the track's own direction. Counts as one "
                              "attempt for every damaged region in between. Shift-click a region on the same "
                              "track to extend the range to it; Ctrl-click adds or removes one region.</span>")
            self.read_hdr.setText("Read them together")
        elif tr is not None:
            self.eyebrow.setText("MANUAL · WHOLE TRACK")
            self.title.setText(f"Track {tr['track']}")
            self.info.setText(f"<b style='color:{T.BAD_FG}'>{tr['bad']:,}</b> blocks still bad in "
                              f"{tr['regions']} damaged region{'s' if tr['regions'] != 1 else ''}<br>"
                              f"<span style='color:{T.MUTED}'>One continuous pass from the start of the track to its "
                              f"end, in its own direction, as in the survey. Counts as one attempt for every "
                              f"region on it.</span>")
            self.read_hdr.setText("Read the whole track")
        elif r is None:
            self.eyebrow.setText("MANUAL RECOVERY")
            self.title.setText("Region recovered")
            self.info.setText(f"<span style='color:{T.OK_FG}'>✓</span> No damaged blocks left in this stretch. "
                              "Pick another region on the map, or close.")
        else:
            self.eyebrow.setText("MANUAL RECOVERY")
            self.title.setText(f"Region {r['id']}")
            self.info.setText(f"Track {r['track']} · blocks {r['first_addr']:,}–{r['last_addr']:,} · "
                              f"<b style='color:{T.BAD_FG}'>{r['unrecovered']}</b> of {r['blocks']} still bad<br>"
                              f"<span style='color:{T.MUTED}'>Attempts {r['passes']} of {r['budget']} · "
                              f"passed over {r.get('wear', 0)}×</span>")
            self.read_hdr.setText("Re-read")
        mine = self.running in ("measure_alignment", "manual_reread", "manual_track", "manual_span")
        idle = not self.busy
        has = (r is not None and r.get("unrecovered", 0) > 0) or (tr is not None and tr["bad"] > 0)
        if mine and self.running == "measure_alignment":
            self.align_btn.setText("Pause after this pass")
            self.align_btn.setEnabled(True)
        else:
            self.align_btn.setText("Measure again" if self.alignment else "Measure alignment")
            self.align_btn.setEnabled(idle and r is not None)
        if mine and self.running in ("manual_reread", "manual_track", "manual_span"):
            self.reread_btn.setText("Pause after this pass")
            self.reread_btn.setEnabled(True)
            set_kind(self.reread_btn, None)
        else:
            self.reread_btn.setText("Re-read together" if tr is not None and "span" in tr else
                                    "Read whole track" if tr is not None else "Re-read region")
            self.reread_btn.setEnabled(idle and has)
            set_kind(self.reread_btn, "primary")
        for wdg in (self.offset, self.passes, self.close_btn):
            wdg.setEnabled(idle)
        self.update_budget_note()
        self.show_last()
        if idle:
            self.request_cost()

    def on_passes(self):
        self.update_budget_note()
        self.request_cost()

    def request_cost(self):
        r, tr = self.region, self.track
        if (r is None and tr is None) or not self.conn.is_connected() or (tr is not None and "span" in tr and
                                                                        not tr["span"]):
            self.cost.setText("")
            return
        args = ({"regions": tr["span"]} if tr is not None and "span" in tr else
                {"track": tr["track"]} if tr is not None else {"region": r["id"]})
        key = (tuple(args.items()), self.passes.value())
        self.cost_key = key
        self.conn.call("estimate_read", callback=lambda ev, key=key: self.show_cost(ev, key),
                       passes=self.passes.value(), **args)

    def show_cost(self, ev, key):
        if key != getattr(self, "cost_key", None):  # noqa: SIM102
            return
        e = ev.get("result") if ev.get("ok") else None
        if not e:
            self.cost.setText("")
            return
        mins = e["seconds"] / 60
        when = f"about {mins:.0f} min" if mins >= 1.5 else f"about {e['seconds']} s"
        self.cost.setText(f"<span style='color:{T.MUTED}'>Cost to the tape:</span> about <b>{e['feet']:,} ft</b> of "
                          f"travel, <b>{e['starts']}</b> motor start{'s' if e['starts'] != 1 else ''} "
                          f"(moving there included), {when} with rests")

    def show_result(self, res):
        self.last = res
        self.show_last()
        import time as _t
        n = res.get("passes", 0)
        rec, still = res.get("recovered", 0), res.get("still_bad", 0)
        q = res.get("quality") or {}
        qtxt = (f" · quality {q['now']:.0f} (was {q['before']:.0f})" if q.get("now") is not None else "")
        col = T.OK_FG if not still else (T.SELECT if rec else T.BAD_FG)
        line = (f"<span style='color:{T.MUTED}'>{_t.strftime('%H:%M')}</span>&nbsp; {html.escape(self.pending_what)}"
                f" · " + (f"<span style='color:{col}'>{rec:,} recovered, {still:,} still bad</span>{qtxt}" if n else
                          f"<span style='color:{T.MUTED}'>did not run</span>"))
        self.history.insert(0, line)
        del self.history[12:]
        self.hist.setText("<br>".join(self.history))
        self.hist_title.show()
        self.hist.show()

    def show_last(self):
        res = self.last
        if not res:
            self.result.hide()
            return
        rec, still = res.get("recovered", 0), res.get("still_bad", 0)
        n = res.get("passes", 0)
        if not n:
            why = ("the condition monitor stopped it on the way there (see the warning above the map)"
                   if (res.get("summary") or {}).get("condition") else "it was paused or stopped before it began")
            self.result.setText(f"<span style='color:{T.MUTED}'>The read did not run: {why}.</span>")
            self.result.show()
            return
        q = res.get("quality") or {}
        qtxt = ""
        if q.get("now") is not None:
            diff = q["now"] - q["before"]
            col = T.BAD_FG if diff <= -4 else T.MUTED
            qtxt = (f"<br><span style='color:{T.MUTED}'>Timing quality on the {q['n']:,} blocks also read "
                    f"cleanly before:</span> <span style='color:{col}'>{q['now']:.0f} (was {q['before']:.0f})"
                    "</span>")
        self.result.setText(f"<b>Last read</b> ({n} pass{'es' if n != 1 else ''}): "
                            f"<span style='color:{T.OK_FG}'>{rec:,} recovered</span>, "
                            f"<b style='color:{T.BAD_FG if still else T.OK_FG}'>{still:,}</b> still bad" + qtxt)
        self.result.show()

    def update_budget_note(self):
        r, tr = self.region, self.track
        if tr is not None:
            left = tr["budget_left"]
            n = self.passes.value()
            self.budget_note.setText(
                f"Every region on the track has at least {left} attempt{'s' if left != 1 else ''} left in its wear "
                "budget." if n <= left else
                f"<span style='color:{T.SELECT}'>Some regions on this track go over their wear budget "
                f"({max(0, left)} left)</span>. You will be asked to confirm.")
            return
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
        if self.running in ("manual_reread", "manual_track", "manual_span"):
            self.conn.call("pause")
            self.reread_btn.setText("Pausing after this pass...")
            self.reread_btn.setEnabled(False)
            return
        r, tr = self.region, self.track
        if r is None and tr is None:
            return
        n = self.passes.value()
        off = self.offset.currentData() or 0
        offt = f", offset {off:+d}" if off else ""
        self.pending_what = (f"{tr['regions']} region{'s' if tr['regions'] != 1 else ''} on track {tr['track']}"
                             if tr is not None and "span" in tr else
                             f"track {tr['track']} (whole)" if tr is not None else
                             f"region {r['id']}, track {r['track']}") + f" × {n}{offt}"
        from PySide6.QtWidgets import QMessageBox
        if tr is not None:
            over = n > tr["budget_left"]
            if over and QMessageBox.question(
                    self, "Over the wear budget",
                    f"Some damaged regions on track {tr['track']} have used up their re-read attempts.\n\n"
                    f"{n} whole-track pass{'es' if n != 1 else ''} will add wear to the whole track. Continue?") \
                    != QMessageBox.Yes:
                return
            if "span" in tr:
                self.run_action("manual_span", regions=tr["span"], offset=self.offset.currentData() or 0,
                                passes=n, confirm_over_budget=over)
            else:
                self.run_action("manual_track", track=tr["track"], offset=self.offset.currentData() or 0,
                                passes=n, confirm_over_budget=over)
            return
        over = r["passes"] + n > r["budget"]
        if over:
            q = QMessageBox.question(
                self, "Over the wear budget",
                f"Region {r['id']} has used {r['passes']} of its {r['budget']} re-read attempts, and the tape has "
                f"passed over it {r.get('wear', 0)} times.\n\n{n} more pass{'es' if n != 1 else ''} will add wear "
                "to this part of the tape. Continue?")
            if q != QMessageBox.Yes:
                return
        self.run_action("manual_reread", region=r["id"], direction="auto",
                        offset=self.offset.currentData() or 0, passes=n, alternate=False,
                        confirm_over_budget=over)
