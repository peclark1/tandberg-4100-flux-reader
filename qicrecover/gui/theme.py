"""Look of the app: one dark palette, fonts, and the Qt stylesheet. Colour is kept for data (good / recovered /
bad); controls use neutral greys with one light 'primary' button style."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPixmap

BG = "#121418"          # window
BAR = "#16191E"         # header / footer
CARD = "#1A1D23"        # cards
RAISED = "#20242B"      # inputs, hover
ROW = "#1F232A"         # list rows
LINE = "#2A2F38"        # borders
LINE2 = "#3A404B"       # control borders
TRACK = "#2B3038"       # unread tape / progress trough
TEXT = "#E8EAEE"
BODY = "#C9CED6"
MUTED = "#9BA3AF"
FAINT = "#6B7280"

GOOD = "#3E6A33"        # good blocks on the map (muted so damage stands out)
GOOD_FG = "#6DBE5A"     # good as a foreground (icons, dots)
RECOVERED = "#4C8DF6"
BAD = "#F0644F"
BAD_FG = "#FF9A8C"
OK_FG = "#8FD47C"
SELECT = "#F2C46D"
DANGER = "#C62F2F"

PHASE = {  # badge text, background, foreground
    "idle": ("IDLE", "#262A32", BODY), "ready": ("READY", "#262A32", BODY),
    "setup": ("SETUP", "#1E2F4D", "#9BC2FF"), "survey": ("SURVEY", "#1E2F4D", "#9BC2FF"),
    "position": ("POSITIONING", "#1E2F4D", "#9BC2FF"), "reread": ("RE-READ", "#2A2650", "#B9B2FF"),
    "rest": ("RESTING", "#3A2E14", SELECT), "decode": ("DECODING", "#262A32", BODY),
    "align": ("ALIGNING", "#173A33", "#7FD8C0"),
    "done": ("DONE", "#22361E", OK_FG), "paused": ("PAUSED", "#262A32", BODY),
    "stopped": ("STOPPED", "#4A2420", BAD_FG), "interlock": ("SAFETY STOP", "#4A2420", BAD_FG),
    "manual": ("MANUAL", "#3D2A1E", "#F0A577"),
    "condition": ("CHECK HEAD / TAPE", "#3A2E14", SELECT),
}

SANS = ["Inter", "Cantarell", "Ubuntu", "Noto Sans", "Segoe UI", "Helvetica Neue", "Arial"]
MONO = ["JetBrains Mono", "Ubuntu Mono", "DejaVu Sans Mono", "Menlo", "Consolas", "monospace"]
MONO_CSS = ", ".join(f"'{f}'" for f in MONO[:-1]) + ", monospace"


def font(px=14, weight=QFont.Normal, mono=False):
    f = QFont()
    f.setFamilies(MONO if mono else SANS)
    f.setPixelSize(px)
    f.setWeight(weight if isinstance(weight, QFont.Weight) else QFont.Weight(int(weight)))
    return f


QSS = f"""
QMainWindow, QWidget#root {{ background: {BG}; }}
QWidget {{ color: {TEXT}; font-size: 14px; }}
QLabel {{ background: transparent; }}
QFrame#header {{ background: {BAR}; border-bottom: 1px solid {LINE}; }}
QFrame#footer {{ background: {BAR}; border-top: 1px solid {LINE}; }}
QFrame#stepper {{ background: {BG}; border-bottom: 1px solid {LINE}; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 12px; }}
QFrame#card[alert="true"] {{ border: 2px solid {BAD}; }}
QLabel[role="eyebrow"] {{ color: {MUTED}; font-size: 12px; font-weight: 600; letter-spacing: 1px; }}
QLabel[role="muted"] {{ color: {MUTED}; font-size: 12px; }}
QLabel[role="body"] {{ color: {BODY}; }}
QLabel[role="h1"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="h2"] {{ font-size: 18px; font-weight: 600; }}
QLabel[role="h3"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="headline"] {{ font-size: 20px; font-weight: 600; }}
QLabel[role="detail"] {{ color: {BODY}; font-size: 15px; }}
QLabel[role="chip"] {{ border: 1px solid {LINE}; border-radius: 11px; padding: 3px 10px; color: {BODY};
                       font-size: 12px; }}
QLabel[role="chip-warn"] {{ background: #3A2E14; border-radius: 11px; padding: 3px 10px; color: {SELECT};
                            font-size: 12px; }}
QPushButton {{ background: transparent; border: 1px solid {LINE2}; border-radius: 8px; padding: 0 14px;
               min-height: 38px; color: {TEXT}; font-weight: 500; }}
QPushButton:hover {{ background: {RAISED}; }}
QPushButton:disabled {{ color: {FAINT}; border-color: {LINE}; }}
QPushButton[kind="primary"] {{ background: {TEXT}; color: {BG}; border: none; font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background: #FFFFFF; }}
QPushButton[kind="primary"]:disabled {{ background: {TRACK}; color: {FAINT}; }}
QPushButton[big="true"] {{ min-height: 46px; font-size: 15px; border-radius: 10px; }}
QPushButton#stop {{ border: 2px solid {DANGER}; color: #FF8A80; font-weight: 700; min-height: 38px;
                    padding: 0 18px; letter-spacing: 1px; }}
QPushButton#stop[moving="true"] {{ background: {DANGER}; color: #FFFFFF; }}
QPushButton#collapse {{ text-align: left; border: 1px solid {LINE}; border-radius: 12px; background: {CARD};
                        min-height: 44px; padding: 0 16px; }}
QPushButton#collapse[alert="true"] {{ border: 2px solid {BAD}; }}
QPushButton#small {{ min-height: 30px; padding: 0 10px; font-size: 12px; color: {BODY}; border-color: {LINE};
                     border-radius: 6px; }}
QPushButton#small:checked {{ background: {RAISED}; color: {TEXT}; border-color: {MUTED}; }}
QPlainTextEdit#log {{ background: {BAR}; border: none; border-top: 1px solid {LINE}; color: {BODY};
                      font-family: {MONO_CSS}; font-size: 12px; }}
QListWidget#feed {{ background: transparent; border: none; outline: none; }}
QListWidget#feed::item {{ background: transparent; border: none; }}
QListWidget#feed::item:selected {{ background: transparent; }}
QProgressBar {{ background: {TRACK}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ background: {TEXT}; border-radius: 3px; }}
QProgressBar#rest::chunk {{ background: {SELECT}; }}
QSpinBox, QComboBox {{ background: {RAISED}; border: 1px solid {LINE2}; border-radius: 6px; padding: 3px 8px;
                       min-height: 28px; }}
QSpinBox {{ padding-right: 22px; }}
QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 20px; border: none;
                                              border-left: 1px solid {LINE2}; background: {RAISED}; }}
QSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {LINE2}; }}
QSpinBox::up-arrow {{ image: url(%UP%); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url(%DOWN%); width: 10px; height: 10px; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url(%DOWN%); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {RAISED}; selection-background-color: {LINE2}; }}
QCheckBox {{ spacing: 10px; color: {BODY}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid #5A616D; border-radius: 4px;
                        background: {RAISED}; }}
QCheckBox::indicator:checked {{ background: {TEXT}; border-color: {TEXT}; image: url(%CHECK%); }}
QCheckBox::indicator:disabled {{ border-color: {LINE}; }}
QToolTip {{ background: #262A32; color: {TEXT}; border: 1px solid {LINE2}; padding: 8px; }}
QScrollArea {{ background: transparent; border: none; }}
QWidget#rail, QWidget#railview {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE2}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QSplitter::handle {{ background: {BG}; }}
QMessageBox {{ background: {CARD}; }}
"""


def apply(app):
    app.setStyle("Fusion")
    p = QPalette()
    for role, c in ((QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, RAISED),
                    (QPalette.AlternateBase, ROW), (QPalette.Text, TEXT), (QPalette.Button, RAISED),
                    (QPalette.ButtonText, TEXT), (QPalette.Highlight, "#3B5B8F"),
                    (QPalette.HighlightedText, "#FFFFFF"), (QPalette.ToolTipBase, "#262A32"),
                    (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, FAINT), (QPalette.Mid, LINE)):
        p.setColor(role, QColor(c))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(FAINT))
    app.setPalette(p)
    app.setFont(font(14))
    import os
    import tempfile
    check = os.path.join(tempfile.gettempdir(), "qicrecover-check.svg")
    with open(check, "w") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7" '
                f'fill="none" stroke="{BG}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    icons = {"%CHECK%": check}
    for key, path_d in (("%UP%", "M3 10l5-5 5 5"), ("%DOWN%", "M3 6l5 5 5-5")):
        fn = os.path.join(tempfile.gettempdir(), f"qicrecover-{key.strip('%').lower()}.svg")
        with open(fn, "w") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="{path_d}" fill="none" '
                    f'stroke="{BODY}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>')
        icons[key] = fn
    qss = QSS
    for key, fn in icons.items():
        qss = qss.replace(key, fn.replace(os.sep, "/"))
    app.setStyleSheet(qss)


def repolish(w):
    w.style().unpolish(w)
    w.style().polish(w)


def svg_pixmap(svg: str, size: int) -> QPixmap:
    from PySide6.QtSvg import QSvgRenderer
    r = QSvgRenderer(QByteArray(svg.encode()))
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    from PySide6.QtCore import QRectF
    r.render(p, QRectF(0, 0, size, size))
    p.end()
    return pm


LOGO_SVG = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{TEXT}" '
            'stroke-width="1.6"><rect x="2.5" y="5" width="19" height="14" rx="2"/><circle cx="8" cy="12" r="2.5"/>'
            '<circle cx="16" cy="12" r="2.5"/><path d="M8 14.5h8"/></svg>')
