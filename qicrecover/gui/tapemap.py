"""Tape map: tracks as rows, physical position along the tape as columns."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QToolTip, QWidget

UNREAD, GOOD, RECOVERED, BAD, BLANK = 0, 1, 2, 3, 4
COLORS = {UNREAD: QColor("#D1D1D1"), GOOD: QColor("#97C459"), RECOVERED: QColor("#378ADD"),
          BAD: QColor("#E24B4A"), BLANK: QColor("#F1EFE8")}
NAMES = {UNREAD: "not read yet", GOOD: "good", RECOVERED: "recovered", BAD: "bad", BLANK: "no data"}
PRIORITY = {BLANK: 0, UNREAD: 1, GOOD: 2, RECOVERED: 3, BAD: 4}
LEFT, TOP, ROW_H, ROW_GAP, BOTTOM = 70, 26, 22, 6, 34
MIN_ROW = 9


class TapeMap(QWidget):
    regionSelected = Signal(dict)
    hoverBlocks = Signal(int, int, int, object)     # track, first addr, last addr, global position

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = None
        self.head = None              # (track, pos, direction)
        self.selected = None
        self.setMouseTracking(True)
        self.setMinimumHeight(200)

    # ---------------- data
    def set_data(self, data):
        self.data = data if data and data.get("cartridge") else None
        if self.selected is not None and self.data:
            ids = {r["id"]: r for r in self.data["regions"]}
            sel = ids.get(self.selected)
            if sel:
                self.regionSelected.emit(sel)
        self.updateGeometry()
        self.update()

    def set_head(self, track, pos, direction):
        self.head = (track, pos, direction)
        self.update()

    def _n(self):
        return self.data["cartridge"]["tracks"] if self.data else 15

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(800, TOP + self._n() * (ROW_H + ROW_GAP) + BOTTOM)

    def minimumSizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(400, TOP + self._n() * (MIN_ROW + 3) + BOTTOM)

    def _rows(self):
        """Row height and gap that fit the widget's height."""
        n = self._n()
        pitch = max(MIN_ROW + 3, min(ROW_H + ROW_GAP, (self.height() - TOP - BOTTOM) / n))
        gap = max(3.0, pitch * 0.2)
        return pitch - gap, pitch

    # ---------------- geometry
    def _geo(self):
        c = self.data["cartridge"]
        w = max(50, self.width() - LEFT - 16)
        return c, w

    def _x(self, pos):
        c, w = self._geo()
        return LEFT + max(0.0, min(1.0, (pos + 120) / (c["track_length"] + 120))) * w

    def _pos_of_x(self, x):
        c, w = self._geo()
        return (x - LEFT) / w * (c["track_length"] + 120) - 120

    def _row_y(self, track):
        return TOP + track * self._rows()[1]

    def _block_pos(self, track, addr):
        c = self.data["cartridge"]
        if track % 2 == 0:
            return c["lead_in"] + addr * c["counts_per_block"]
        return c["track_length"] - c["lead_in"] - (addr + 1) * c["counts_per_block"]

    # ---------------- painting
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pal = self.palette()
        p.fillRect(self.rect(), pal.base())
        text = pal.text().color()
        muted = QColor(text)
        muted.setAlpha(150)
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * 0.9)
        p.setFont(f)
        if not self.data:
            p.setPen(muted)
            p.drawText(self.rect(), Qt.AlignCenter, "No cartridge yet - run Setup")
            return
        c, w = self._geo()
        rh = self._rows()[0]
        p.setPen(muted)
        p.drawText(QRectF(LEFT, 4, 120, 18), Qt.AlignLeft | Qt.AlignVCenter, "Start of tape")
        p.drawText(QRectF(LEFT + w - 120, 4, 120, 18), Qt.AlignRight | Qt.AlignVCenter, "End of tape")
        for t, row in enumerate(self.data["rows"]):
            y = self._row_y(t)
            p.setPen(text)
            arrow = "→" if t % 2 == 0 else "←"
            p.drawText(QRectF(4, y, LEFT - 10, rh), Qt.AlignRight | Qt.AlignVCenter, f"{t} {arrow}")
            p.fillRect(QRectF(LEFT, y, w, rh), COLORS[UNREAD].lighter(115))
            prio = [-1] * (int(w) + 2)
            for start, count, st in row:
                if st == BLANK:
                    x0, x1 = LEFT, LEFT + w
                else:
                    pa = self._block_pos(t, start)
                    pb = self._block_pos(t, start + count - 1)
                    x0, x1 = sorted((self._x(pa), self._x(pb + c["counts_per_block"])))
                i0, i1 = int(x0 - LEFT), max(int(x0 - LEFT) + 1, int(x1 - LEFT + 0.999))
                for i in range(max(0, i0), min(len(prio), i1)):
                    if PRIORITY[st] > (PRIORITY.get(prio[i], -1) if prio[i] >= 0 else -1):
                        prio[i] = st
            i = 0
            while i < len(prio):
                if prio[i] < 0:
                    i += 1
                    continue
                j = i
                while j < len(prio) and prio[j] == prio[i]:
                    j += 1
                p.fillRect(QRectF(LEFT + i, y, j - i, rh), COLORS[prio[i]])
                i = j
        # regions
        for r in self.data["regions"]:
            y = self._row_y(r["track"])
            x0, x1 = self._x(r["start"]), self._x(r["end"])
            rect = QRectF(x0 - 3, y - 3, max(6.0, x1 - x0 + 6), rh + 6)
            sel = r["id"] == self.selected
            pen = QPen(QColor("#BA7517") if r["unrecovered"] else QColor("#185FA5"), 2.5 if sel else 1.2)
            if not sel:
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect, 3, 3)
        # head
        if self.head:
            t, pos, d = self.head
            if 0 <= t < len(self.data["rows"]):
                x, y = self._x(pos), self._row_y(t)
                p.setPen(QPen(QColor("#2C2C2C"), 1.5))
                p.drawLine(QPointF(x, TOP - 6), QPointF(x, self._row_y(len(self.data["rows"]) - 1) + rh + 4))
                tri = QPolygonF([QPointF(x - 6, y - 9), QPointF(x + 6, y - 9), QPointF(x, y - 1)])
                p.setBrush(QColor("#2C2C2C") if d else Qt.NoBrush)
                p.drawPolygon(tri)
        # legend
        ly = self._row_y(len(self.data["rows"])) + 6
        x = LEFT
        for st in (GOOD, RECOVERED, BAD, UNREAD, BLANK):
            p.fillRect(QRectF(x, ly + 3, 14, 12), COLORS[st])
            p.setPen(text)
            p.drawText(QRectF(x + 20, ly, 110, 18), Qt.AlignLeft | Qt.AlignVCenter, NAMES[st])
            x += 130
        p.setPen(QPen(QColor("#BA7517"), 1.2, Qt.DashLine))
        p.drawRoundedRect(QRectF(x, ly + 2, 16, 14), 3, 3)
        p.setPen(text)
        p.drawText(QRectF(x + 22, ly, 160, 18), Qt.AlignLeft | Qt.AlignVCenter, "damaged region")

    # ---------------- interaction
    def _region_at(self, pt):
        if not self.data:
            return None
        rh = self._rows()[0]
        for r in self.data["regions"]:
            y = self._row_y(r["track"])
            x0, x1 = self._x(r["start"]), self._x(r["end"])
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
        if not (0 <= t < len(self.data["rows"])) or pt.x() < LEFT or (pt.y() - TOP) % self._rows()[1] > \
                self._rows()[0] + 2:
            QToolTip.hideText()
            return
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

    def mousePressEvent(self, ev):
        r = self._region_at(ev.position())
        self.selected = r["id"] if r else None
        if r:
            self.regionSelected.emit(r)
        self.update()
