"""Small building blocks for the window: cards, labels, the step pills, a phase badge, a collapsible section."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)

from . import theme as T


def label(text="", role=None, wrap=False, rich=False):
    l = QLabel(text)
    if role:
        l.setProperty("role", role)
    if wrap:
        l.setWordWrap(True)
    l.setTextFormat(Qt.RichText if rich else Qt.AutoText)
    return l


def button(text, slot=None, kind=None, name=None):
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if name:
        b.setObjectName(name)
    if slot:
        b.clicked.connect(slot)
    b.setCursor(Qt.PointingHandCursor)
    return b


def set_kind(btn, kind):
    if btn.property("kind") != kind:
        btn.setProperty("kind", kind)
        T.repolish(btn)


class Card(QFrame):
    def __init__(self, parent=None, padding=(18, 16, 18, 16), spacing=10):
        super().__init__(parent)
        self.setObjectName("card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(*padding)
        self.lay.setSpacing(spacing)

    def set_alert(self, on):
        if bool(self.property("alert")) != on:
            self.setProperty("alert", on)
            T.repolish(self)


class Badge(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.phase = None
        self.set_phase("idle")

    def set_phase(self, phase):
        if phase == self.phase:
            return
        self.phase = phase
        text, bg, fg = T.PHASE.get(phase, (phase.upper(), "#262A32", T.BODY))
        self.setText(text)
        self.setStyleSheet(f"background:{bg};color:{fg};font-size:11px;font-weight:700;letter-spacing:1px;"
                           "border-radius:10px;padding:3px 10px")


class StepPill(QAbstractButton):
    """One step of the top stepper: circle with ✓ or number, label; pill background when current."""

    def __init__(self, index, text, parent=None):
        super().__init__(parent)
        self.index, self.text_ = index, text
        self.state = "todo"            # done / current / todo
        self.setCursor(Qt.PointingHandCursor)
        self.setFont(T.font(13, 500))

    def set_state(self, state):
        self.state = state
        self.setFont(T.font(13, 600 if state == "current" else 500))
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        w = QFontMetrics(self.font()).horizontalAdvance(self.text_)
        return QSize(6 + 22 + 8 + w + 14, 34)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect()
        cur, done = self.state == "current", self.state == "done"
        dim = not self.isEnabled() and not cur
        if cur:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#262A32"))
            p.drawRoundedRect(QRectF(r), r.height() / 2, r.height() / 2)
        elif self.underMouse() and self.isEnabled():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.RAISED))
            p.drawRoundedRect(QRectF(r), r.height() / 2, r.height() / 2)
        cy = r.height() / 2
        circ = QRectF(6, cy - 11, 22, 22)
        bg, fg = ((T.TEXT, T.BG) if cur else ("#2F4A2A", T.OK_FG) if done else (T.TRACK, T.MUTED))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(bg))
        p.drawEllipse(circ)
        p.setPen(QColor(fg))
        p.setFont(T.font(12, 700))
        p.drawText(circ, Qt.AlignCenter, "✓" if done else str(self.index + 1))
        col = QColor(T.TEXT if (cur or done) else T.MUTED)
        if dim:
            col.setAlpha(150)
        p.setPen(col)
        p.setFont(self.font())
        p.drawText(QRectF(36, 0, r.width() - 36, r.height()), Qt.AlignLeft | Qt.AlignVCenter, self.text_)


class Stepper(QFrame):
    stepClicked = Signal(int)

    def __init__(self, names, parent=None):
        super().__init__(parent)
        self.setObjectName("stepper")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(6)
        self.pills = []
        for i, n in enumerate(names):
            pill = StepPill(i, n)
            pill.clicked.connect(lambda _=False, i=i: self.stepClicked.emit(i))
            lay.addWidget(pill)
            self.pills.append(pill)
            if i < len(names) - 1:
                line = QFrame()
                line.setFixedSize(24, 1)
                line.setStyleSheet(f"background:{T.LINE2}")
                lay.addWidget(line, 0, Qt.AlignVCenter)
        lay.addStretch(1)


class Collapsible(QWidget):
    """A one-line header button that opens a body below it."""

    def __init__(self, title, hint, body: QWidget, parent=None):
        super().__init__(parent)
        self.title, self.hint = title, hint
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.head = QPushButton()
        self.head.setObjectName("collapse")
        self.head.setCursor(Qt.PointingHandCursor)
        self.head.clicked.connect(lambda: self.set_open(not self.open))
        self.body = Card(padding=(16, 12, 16, 14))
        self.body.lay.addWidget(body)
        lay.addWidget(self.head)
        lay.addWidget(self.body)
        self.open = True
        self.set_open(False)

    def set_open(self, on):
        self.open = on
        self.body.setVisible(on)
        self.head.setText(f"{'▾' if on else '▸'}   {self.title}" + (f"        {self.hint}" if not on else ""))

    def set_alert(self, on):
        if bool(self.head.property("alert")) != on:
            self.head.setProperty("alert", on)
            T.repolish(self.head)
        self.body.set_alert(on)
