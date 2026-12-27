"""Start window: real drive or simulator, which serial port and tape device, and which project.

Shown when the app is started without --sim / --real / --connect (the menu entry and a bare `qicrecover`).
The last choices are remembered (QSettings "qicrecover/start").
"""
import glob
import json
import os
import re
import time

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QRadioButton, QVBoxLayout)

from .widgets import button, label

PROJECTS = os.path.expanduser("~/qic-projects")


def serial_ports():
    """[(label, device)] for connected USB serial adapters, by-id names first."""
    out, seen = [], set()
    for link in sorted(glob.glob("/dev/serial/by-id/*")):
        dev = os.path.realpath(link)
        desc = by_id_label(os.path.basename(link))
        out.append((f"{dev}   {desc}", dev))
        seen.add(dev)
    for dev in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")):
        if dev not in seen:
            out.append((dev, dev))
    return out


def by_id_label(name):
    """usb-FTDI_FT232R_USB_UART_ABBL9PZO-if00-port0 -> 'FTDI FT232R USB UART, serial ABBL9PZO' (the serial is the
    last _-separated part; the product name can itself contain underscores)."""
    m = re.match(r"usb-(.+)-if\d+", name)
    if not m:
        return name
    parts = m.group(1).split("_")
    if len(parts) < 3:
        return " ".join(parts)
    return f"{parts[0]} {' '.join(parts[1:-1])}, serial {parts[-1]}"


def tape_devices():
    return sorted(glob.glob("/dev/nst[0-9]*")) or ["/dev/nst0"]


def projects(root=PROJECTS):
    """[(label, path)] of existing projects, newest first."""
    found = []
    for d in glob.glob(os.path.join(root, "*")):
        pj = os.path.join(d, "project.json")
        if not os.path.isfile(pj):
            continue
        try:
            meta = json.load(open(pj))
        except (OSError, ValueError):
            meta = {}
        cart = meta.get("cartridge") or {}
        done = len(meta.get("track_done", []))
        what = f"{cart.get('format', '?')}, {done} track{'s' if done != 1 else ''} read" if cart else "not set up"
        mt = os.path.getmtime(pj)
        found.append((mt, f"{os.path.basename(d)}   ({what}, {time.strftime('%Y-%m-%d', time.localtime(mt))})", d))
    return [(lbl, d) for _, lbl, d in sorted(found, reverse=True)]


def clean_name(name):
    """Folder-safe project name: letters, digits, space . _ - (others become -)."""
    return re.sub(r"[^\w .-]+", "-", name.strip(), flags=re.UNICODE).strip(" .-")


class StartDialog(QDialog):
    def __init__(self, parent=None, root=PROJECTS):
        super().__init__(parent)
        self.root = root
        self.setWindowTitle("QIC tape recovery")
        self.setMinimumWidth(620)
        self.st = QSettings("qicrecover", "start")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(label("Start", "h2"))

        # drive
        lay.addWidget(label("DRIVE", "eyebrow"))
        self.real = QRadioButton("Tandberg TDC 4100 (real drive)")
        self.sim = QRadioButton("Simulator (nothing touches hardware)")
        g = QButtonGroup(self)
        g.addButton(self.real)
        g.addButton(self.sim)
        (self.sim if self.st.value("mode", "real") == "sim" else self.real).setChecked(True)
        lay.addWidget(self.real)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setContentsMargins(26, 0, 0, 0)
        self.serial = QComboBox()
        self.serial.setEditable(True)
        for lbl, dev in serial_ports():
            self.serial.addItem(lbl, dev)
        last = self.st.value("serial", "")
        i = self.serial.findData(last)
        if i >= 0:
            self.serial.setCurrentIndex(i)
        elif self.serial.count() == 0:
            self.serial.setEditText(last or "/dev/ttyUSB0")
        self.tape = QComboBox()
        self.tape.setEditable(True)
        self.tape.addItems(tape_devices())
        self.tape.setCurrentText(self.st.value("tape", self.tape.itemText(0)))
        grid.addWidget(label("Service port", "body"), 0, 0)
        grid.addWidget(self.serial, 0, 1)
        grid.addWidget(label("Tape device", "body"), 1, 0)
        grid.addWidget(self.tape, 1, 1)
        lay.addLayout(grid)
        self.drive_note = label("", "muted", wrap=True)
        lay.addWidget(self.drive_note)
        lay.addWidget(self.sim)

        # project
        lay.addWidget(label("PROJECT", "eyebrow"))
        self.new = QRadioButton("New project")
        self.open = QRadioButton("Open a project")
        pg = QButtonGroup(self)
        pg.addButton(self.new)
        pg.addButton(self.open)
        self.name = QLineEdit()
        self.name.setPlaceholderText("a name for this cartridge, e.g. cart-017 backup 1991")
        row = QHBoxLayout()
        row.addWidget(self.new)
        row.addWidget(self.name, 1)
        lay.addLayout(row)
        self.existing = QComboBox()
        for lbl, d in projects(root):
            self.existing.addItem(lbl, d)
        row2 = QHBoxLayout()
        row2.addWidget(self.open)
        row2.addWidget(self.existing, 1)
        row2.addWidget(button("Browse…", self._browse))
        lay.addLayout(row2)
        self.where = label("", "muted", wrap=True)
        lay.addWidget(self.where)
        (self.open if self.existing.count() and self.st.value("project_mode", "new") == "open" else self.new
         ).setChecked(True)
        lastp = self.st.value("project", "")
        j = self.existing.findData(lastp)
        if j >= 0:
            self.existing.setCurrentIndex(j)

        self.err = QLabel("")
        self.err.setStyleSheet("color: #FF9A8C;")
        self.err.setWordWrap(True)
        lay.addWidget(self.err)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(button("Cancel", self.reject))
        self.go = button("Start", self._accept, "primary")
        btns.addWidget(self.go)
        lay.addLayout(btns)

        for w in (self.real, self.sim, self.new, self.open):
            w.toggled.connect(self._update)
        self.name.textChanged.connect(self._update)
        # using a field selects its option: typing a name means "new", picking from the list means "open"
        self.name.textEdited.connect(lambda _t: self.new.setChecked(True))
        self.existing.activated.connect(lambda _i: self.open.setChecked(True))
        self.existing.currentIndexChanged.connect(self._update)
        self.serial.editTextChanged.connect(self._update)
        self.tape.editTextChanged.connect(self._update)
        self._update()
        self.name.setFocus()

    # --- helpers ---
    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Open a project folder", self.root)
        if d:
            if self.existing.findData(d) < 0:
                self.existing.insertItem(0, os.path.basename(d), d)
            self.existing.setCurrentIndex(self.existing.findData(d))
            self.open.setChecked(True)

    def serial_device(self):
        i = self.serial.currentIndex()
        txt = self.serial.currentText().strip()
        if i >= 0 and self.serial.itemText(i) == txt:
            return self.serial.itemData(i)
        return txt.split()[0] if txt else ""

    def project_dir(self):
        if self.new.isChecked():
            n = clean_name(self.name.text())
            return os.path.join(self.root, n) if n else ""
        return self.existing.currentData() or ""

    def _problems(self):
        out = []
        real = self.real.isChecked()
        for w in (self.serial, self.tape):
            w.setEnabled(real)
        if real:
            dev, tape = self.serial_device(), self.tape.currentText().strip()
            if not dev or not os.path.exists(dev):
                out.append(f"service port {dev or '(none)'} not found - is the adapter plugged in?")
            if not os.path.exists(tape):
                out.append(f"{tape} not found - if the drive was switched on after the PC, rescan the SCSI bus: "
                           "echo \"- - -\" | sudo tee /sys/class/scsi_host/host*/scan")
        p = self.project_dir()
        if self.new.isChecked():
            if not p:
                out.append("give the new project a name")
            elif os.path.exists(p):
                out.append(f"{p} already exists - choose another name, or open it as a project")
        elif not p:
            out.append("choose a project to open")
        return out

    def _update(self, *_):
        p = self.project_dir()
        self.where.setText(f"Folder: {p}" if p else "")
        probs = self._problems()
        self.err.setText("\n".join(probs))
        self.go.setEnabled(not probs)
        self.drive_note.setText("The drive must be switched on with the cartridge loaded and write-protected."
                                if self.real.isChecked() else "")

    def _accept(self):
        if self._problems():
            return
        self.st.setValue("mode", "real" if self.real.isChecked() else "sim")
        self.st.setValue("serial", self.serial_device())
        self.st.setValue("tape", self.tape.currentText().strip())
        self.st.setValue("project_mode", "new" if self.new.isChecked() else "open")
        self.st.setValue("project", self.project_dir())
        self.accept()

    def choice(self):
        return {"mode": "real" if self.real.isChecked() else "sim", "serial": self.serial_device(),
                "tape": self.tape.currentText().strip(), "project": self.project_dir()}
