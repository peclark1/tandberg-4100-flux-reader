"""Tape map: tracks as rows, physical position along the tape as columns."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QMenu, QToolTip, QWidget

from . import theme as T

UNREAD, GOOD, RECOVERED, BAD, BLANK = 0, 1, 2, 3, 4
COLORS = {UNREAD: QColor(T.TRACK), GOOD: QColor(T.GOOD), RECOVERED: QColor(T.RECOVERED),
          BAD: QColor(T.BAD), BLANK: QColor(T.CARD)}
NAMES = {UNREAD: "not read yet", GOOD: "good", RECOVERED: "recovered", BAD: "bad", BLANK: "no data"}
PRIORITY = {BLANK: 0, UNREAD: 1, GOOD: 2, RECOVERED: 3, BAD: 4}
# timing-quality layer: one hue (blue), dark = as good as is typical for this tape, light = weak. Steps are
# fractions of the tape's own typical quality (median of every block's latest clean read), so the layer means
# the same on drives whose quality scales differ.
QSTEPS = [(0.92, "#0f4a96"), (0.82, "#1b64be"), (0.70, "#338ced"), (0.55, "#84b9f3"), (0.0, "#cce3fd")]
LEFT, TOP, ROW_H, ROW_GAP, BOTTOM, RIGHT = 52, 22, 26, 9, 6, 4
MIN_ROW = 8


class TapeMap(QWidget):
    regionSelected = Signal(dict)
    regionCleared = Signal()
    trackSelected = Signal(int)
    multiSelected = Signal(list)
    moveRequested = Signal(int, int)   # track, block: wind the tape so that block is at the head       # several regions of one track (Ctrl/Shift-click), to read together
    hoverBlocks = Signal(int, int, int, object)     # track, first addr, last addr, global position

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = None
        self.head = None              # (track, pos, direction)
        self.selected = None
        self.extra = []               # more regions picked with Ctrl/Shift-click (same track as `selected`)
        self.sel_track = None         # whole track selected (by its label)
        self.mode = "status"          # or "quality"
        self.setMouseTracking(True)
        self.setMinimumHeight(200)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

    # ---------------- data
    def set_data(self, data):
        old = None
        olds = self.picked() if self.extra else []
        if self.selected is not None and self.data:
            old = next((r for r in self.data["regions"] if r["id"] == self.selected), None)
        self.data = data if data and data.get("cartridge") else None
        if olds and self.data:
            # several regions read together: follow every one that is still damaged, and keep the group
            ids = []
            for o in olds:
                ids += [r["id"] for r in self.data["regions"] if r["track"] == o["track"] and r["first_addr"] <=
                        o["last_addr"] and r["last_addr"] >= o["first_addr"] and r["id"] not in ids]
            self.selected, self.extra = (ids[0], ids[1:]) if ids else (None, [])
            self.multiSelected.emit(self.picked())
            self.updateGeometry()
            self.update()
            return
        if old and self.data:
            # region ids are renumbered when the map is rebuilt: follow the same stretch of tape instead
            same = [r for r in self.data["regions"] if r["track"] == old["track"]
                    and r["first_addr"] <= old["last_addr"] and r["last_addr"] >= old["first_addr"]]
            if same:
                self.selected = same[0]["id"]
                ext = []
                for o in olds:
                    m = [r for r in self.data["regions"] if r["track"] == o["track"] and r["first_addr"] <=
                         o["last_addr"] and r["last_addr"] >= o["first_addr"] and r["id"] != self.selected]
                    ext += [m[0]["id"]] if m else []
                self.extra = ext
                if ext:
                    self.multiSelected.emit(self.picked())
                else:
                    self.regionSelected.emit(same[0])
            else:
                self.selected = None
                self.extra = []
                self.regionCleared.emit()
        self.updateGeometry()
        self.update()

    def set_mode(self, mode):
        self.mode = mode
        self.update()

    def qcolor(self, q, ref):
        r = q / ref if ref else 1.0
        return next(QColor(c) for lim, c in QSTEPS if r >= lim)

    def set_head(self, track, pos, direction, addr=None):
        """addr: the block at the head, when the engine knows it. The map draws blocks in the tape's nominal
        layout, so the head is drawn at that block, not at the raw counter position (2026-12-31: on a tape whose
        blocks sit up to ~2,000 counts from the nominal layout the head looked short of the block it was at)."""
        self.head = (track, pos, direction, addr)
        self.update()

    def _n(self):
        return self.data["cartridge"]["tracks"] if self.data else 15

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(800, TOP + self._n() * (ROW_H + ROW_GAP) + BOTTOM)

    def heightForWidth(self, w):
        return TOP + self._n() * (ROW_H + ROW_GAP) + BOTTOM

    def minimumSizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(400, TOP + self._n() * (MIN_ROW + 3) + BOTTOM)

    def _rows(self):
        """Row height and gap that fit the widget's height."""
        n = self._n()
        pitch = max(MIN_ROW + 3, min(ROW_H + ROW_GAP, (self.height() - TOP - BOTTOM) / n))
        gap = max(3.0, pitch * 0.28)
        return pitch - gap, pitch

    # ---------------- geometry
    def _geo(self):
        c = self.data["cartridge"]
        w = max(50, self.width() - LEFT - RIGHT)
        return c, w

    def _x(self, pos):
        c, w = self._geo()
        return LEFT + max(0.0, min(1.0, (pos + 120) / (c["track_length"] + 120))) * w

    def _pos_of_x(self, x):
        c, w = self._geo()
        return (x - LEFT) / w * (c["track_length"] + 120) - 120

    def _row_y(self, track):
        return TOP + track * self._rows()[1]

    def _region_x(self, r):
        """Where a region is drawn: from its block numbers, like the blocks themselves (its start/end are
        measured drive positions, which can sit apart from the nominal layout the map draws - 2026-12-31: a
        region near EOT could not be clicked)."""
        c = self.data["cartridge"]
        if "first_addr" in r:
            pa, pb = self._block_pos(r["track"], r["first_addr"]), self._block_pos(r["track"], r["last_addr"])
            return tuple(sorted((self._x(pa), self._x(pb + c["counts_per_block"]))))
        return self._x(r["start"]), self._x(r["end"])

    def _block_pos(self, track, addr):
        c = self.data["cartridge"]
        if track % 2 == 0:
            return c["lead_in"] + addr * c["counts_per_block"]
        return c["track_length"] - c["lead_in"] - (addr + 1) * c["counts_per_block"]

    # ---------------- painting
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        n = self._n()
        rh, pitch = self._rows()
        w = max(50, self.width() - LEFT - RIGHT)
        muted = QColor(T.MUTED)
        p.setFont(T.font(11))
        p.setPen(muted)
        p.drawText(QRectF(LEFT, 0, 100, 16), Qt.AlignLeft | Qt.AlignVCenter, "BOT")
        p.drawText(QRectF(LEFT + w - 100, 0, 100, 16), Qt.AlignRight | Qt.AlignVCenter, "EOT")
        rows = self.data["rows"] if self.data else [[] for _ in range(n)]
        has_reads = any(row and row[0][2] != BLANK for row in rows) if self.data else False
        mono = T.font(11, mono=True)
        for t in range(n):
            y = self._row_y(t)
            row = rows[t] if t < len(rows) else []
            blank = bool(row) and row[0][2] == BLANK
            p.setFont(mono)
            p.setPen(QColor(T.FAINT if blank else T.BODY))
            p.drawText(QRectF(0, y, LEFT - 8, rh), Qt.AlignRight | Qt.AlignVCenter,
                       f"{t} {'→' if t % 2 == 0 else '←'}")
            rect = QRectF(LEFT, y, w, rh)
            if blank:
                pen = QPen(QColor("#343A44"), 1, Qt.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
                continue
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.TRACK if self.data else "#23272E"))
            p.drawRoundedRect(rect, 4, 4)
            if not self.data:
                continue
            c = self.data["cartridge"]
            # one state per pixel column, worst state wins
            prio = [-1] * (int(w) + 2)
            for start, count, st in row:
                pa, pb = self._block_pos(t, start), self._block_pos(t, start + count - 1)
                x0, x1 = sorted((self._x(pa), self._x(pb + c["counts_per_block"])))
                i0, i1 = int(x0 - LEFT), max(int(x0 - LEFT) + 1, int(x1 - LEFT + 0.999))
                for i in range(max(0, i0), min(len(prio), i1)):
                    if prio[i] < 0 or PRIORITY[st] > PRIORITY[prio[i]]:
                        prio[i] = st
            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(rect, 4, 4)
            p.setClipPath(clip)
            i = 0
            while i < len(prio):
                if prio[i] < 0:
                    i += 1
                    continue
                j = i
                while j < len(prio) and prio[j] == prio[i]:
                    j += 1
                width = j - i
                if prio[i] in (BAD, RECOVERED):
                    width = max(width, 3)           # damage stays visible even when tiny
                p.fillRect(QRectF(LEFT + i, y, width, rh), COLORS[prio[i]])
                i = j
            ql = self.data.get("quality") if self.mode == "quality" else None
            if ql and ql.get("ref") and t < len(ql["tracks"]):
                size, ref = ql["bin"], ql["ref"]
                for k, q in enumerate(ql["tracks"][t]):
                    if q < 0:
                        continue
                    pa = self._block_pos(t, k * size)
                    pb = self._block_pos(t, min(c["blocks_per_track"] - 1, (k + 1) * size - 1))
                    x0, x1 = sorted((self._x(pa), self._x(pb + c["counts_per_block"])))
                    p.fillRect(QRectF(x0, y, max(1.0, x1 - x0 + 0.5), rh), self.qcolor(q, ref))
                for i, st in enumerate(prio):                  # damage stays on top, in its status colour
                    if st == BAD:
                        p.fillRect(QRectF(LEFT + i - 1, y, 3, rh), COLORS[BAD])
            p.restore()
            if self.sel_track == t:
                p.setPen(QPen(QColor(T.SELECT), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect.adjusted(-3, -3, 3, 3), 5, 5)
        if self.data:
            for r in self.data["regions"]:             # only the selected region(s) are outlined
                if r["id"] != self.selected and r["id"] not in self.extra:
                    continue
                y = self._row_y(r["track"])
                x0, x1 = self._region_x(r)
                rect = QRectF(x0 - 3, y - 3, max(7.0, x1 - x0 + 6), rh + 6)
                p.setPen(QPen(QColor(T.SELECT), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect, 4, 4)
            if self.head:
                t, pos, d, addr = self.head
                if 0 <= t < n:
                    if addr is not None and 0 <= addr < c["blocks_per_track"] + 2000:
                        pos = self._block_pos(t, addr) + c["counts_per_block"] / 2
                    x, y = self._x(pos), self._row_y(t)
                    p.setPen(QPen(QColor(T.TEXT), 2))
                    p.drawLine(QPointF(x, TOP - 6), QPointF(x, self._row_y(n - 1) + rh + 4))
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(T.TEXT))
                    p.drawPolygon(QPolygonF([QPointF(x - 7, y - 10), QPointF(x + 7, y - 10), QPointF(x, y - 1)]))
        if not has_reads:
            box = QRectF(0, 0, 400, 118)
            box.moveCenter(QPointF(LEFT + w / 2, TOP + n * pitch / 2))
            p.setPen(QPen(QColor(T.LINE), 1))
            bg = QColor(T.CARD)
            bg.setAlpha(235)
            p.setBrush(bg)
            p.drawRoundedRect(box, 12, 12)
            p.setPen(QColor(T.TEXT))
            p.setFont(T.font(15, 600))
            p.drawText(QRectF(box.x(), box.y() + 18, box.width(), 24), Qt.AlignHCenter, "Nothing read yet")
            p.setPen(QColor(T.BODY))
            p.setFont(T.font(13))
            p.drawText(QRectF(box.x() + 24, box.y() + 48, box.width() - 48, 60),
                       Qt.AlignHCenter | Qt.TextWordWrap,
                       "The survey fills this map in, one track at a time. Damaged spots show up in red as "
                       "they are found.")

    def _region_at(self, pt):
        if not self.data:
            return None
        rh = self._rows()[0]
        for r in self.data["regions"]:
            y = self._row_y(r["track"])
            x0, x1 = self._region_x(r)
            if x0 - 5 <= pt.x() <= max(x1, x0 + 2) + 5 and y - 4 <= pt.y() <= y + rh + 4:
                return r
        return None

    def _blocks_at(self, track, x):
        """Block address range under one pixel column of a track row (None outside the data area)."""
        c = self.data["cartridge"]
        cpb = c["counts_per_block"]
        p0, p1 = self._pos_of_x(x - 0.5), self._pos_of_x(x + 0.5)
        if track % 2 == 0:
            a0, a1 = (p0 - c["lead_in"]) / cpb, (p1 - c["lead_in"]) / cpb
        else:
            top = c["track_length"] - c["lead_in"]
            a0, a1 = (top - p1) / cpb - 1, (top - p0) / cpb - 1
        a0, a1 = int(max(0, a0)), int(min(c["blocks_per_track"] - 1, a1))
        return (a0, max(a0, a1)) if a1 >= 0 and a0 < c["blocks_per_track"] else None

    def mouseMoveEvent(self, ev):
        if not self.data:
            return
        pt = ev.position()
        t = int((pt.y() - TOP) // self._rows()[1])
        if not (0 <= t < len(self.data["rows"])) or (pt.y() - TOP) % self._rows()[1] > \
                self._rows()[0] + 2:
            QToolTip.hideText()
            return
        if pt.x() < LEFT:
            self.setCursor(Qt.PointingHandCursor if self._track_label_at(pt) is not None else Qt.ArrowCursor)
            QToolTip.showText(ev.globalPosition().toPoint(), f"Track {t}: click to select the whole track", self)
            return
        self.setCursor(Qt.ArrowCursor)
        rng = self._blocks_at(t, pt.x())
        if rng is None:
            QToolTip.showText(ev.globalPosition().toPoint(), f"Track {t}: leader / end zone, no blocks here", self)
            return
        self.hoverBlocks.emit(t, rng[0], rng[1], ev.globalPosition().toPoint())

    def region_for(self, track, addr):
        for r in (self.data or {}).get("regions", []):
            if r["track"] == track and r["first_addr"] <= addr <= r["last_addr"]:
                return r
        return None

    def _track_label_at(self, pt):
        if not self.data or pt.x() >= LEFT:
            return None
        t = int((pt.y() - TOP) // self._rows()[1])
        rows = self.data["rows"]
        if 0 <= t < len(rows) and not (rows[t] and rows[t][0][2] == BLANK):
            return t
        return None

    def picked(self):
        if not self.data or self.selected is None:
            return []
        ids = [self.selected] + list(self.extra)
        by = {r["id"]: r for r in self.data["regions"]}
        return sorted([by[i] for i in ids if i in by], key=lambda r: r["start"])

    def select_track(self, t):
        self.sel_track, self.selected, self.extra = t, None, []
        self.update()

    def contextMenuEvent(self, ev):
        """Right-click on a track: move the tape so the block under the pointer is at the head."""
        if not self.data:
            return
        pt = ev.pos()
        t = int((pt.y() - TOP) // self._rows()[1])
        rows = self.data["rows"]
        if not (0 <= t < len(rows)) or pt.x() < LEFT or (rows[t] and rows[t][0][2] == BLANK):
            return
        rng = self._blocks_at(t, pt.x())
        if rng is None:
            return
        a = (rng[0] + rng[1]) // 2
        m = QMenu(self)
        act = m.addAction(f"Move the tape here: block {a:,} of track {t} to the head")
        if m.exec(ev.globalPos()) is act:
            self.moveRequested.emit(t, a)

    def mousePressEvent(self, ev):
        t = self._track_label_at(ev.position())
        if t is not None:
            self.select_track(t)
            self.trackSelected.emit(t)
            return
        self.sel_track = None
        r = self._region_at(ev.position())
        cur = self.picked()
        if r and cur and ev.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier) and \
                r["track"] == cur[0]["track"]:
            ids = [x["id"] for x in cur]
            if ev.modifiers() & Qt.ShiftModifier:
                # Shift: everything damaged from the first region picked to this one (the pass reads it anyway)
                lo, hi = min(cur[0]["start"], r["start"]), max(cur[-1]["end"], r["end"])
                ids = [x["id"] for x in sorted(self.data["regions"], key=lambda x: x["start"])
                       if x["track"] == r["track"] and x["start"] >= lo and x["end"] <= hi and x["unrecovered"] > 0]
                if r["id"] not in ids:
                    ids.append(r["id"])
            elif r["id"] in ids:
                ids.remove(r["id"])
            else:
                ids.append(r["id"])
            if not ids:
                self.selected, self.extra = None, []
                self.regionCleared.emit()
            else:
                self.selected, self.extra = ids[0], ids[1:]
                if self.extra:
                    self.multiSelected.emit(self.picked())
                else:
                    self.regionSelected.emit(self.picked()[0])
            self.update()
            return
        self.extra = []
        self.selected = r["id"] if r else None
        if r:
            self.regionSelected.emit(r)
        else:
            self.regionCleared.emit()
        self.update()
