"""Engine connection for the GUI: JSON lines over QTcpSocket, signals for events and replies."""
from __future__ import annotations

import itertools
import json

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QTcpSocket


class EngineConnection(QObject):
    event = Signal(dict)
    connected = Signal()
    disconnected = Signal()

    def __init__(self, port: int, parent=None):
        super().__init__(parent)
        self.port = port
        self.sock = QTcpSocket(self)
        self.sock.readyRead.connect(self._read)
        self.sock.connected.connect(self.connected)
        self.sock.disconnected.connect(self.disconnected)
        self.sock.errorOccurred.connect(self._error)
        self.buf = b""
        self.ids = itertools.count(1)
        self.callbacks = {}
        self.tries = 0

    def connect_to_engine(self):
        self.tries += 1
        self.sock.connectToHost("127.0.0.1", self.port)

    def _error(self, err):
        if self.sock.state() != QAbstractSocket.ConnectedState and self.tries < 60:
            QTimer.singleShot(250, self.connect_to_engine)

    def is_connected(self):
        return self.sock.state() == QAbstractSocket.ConnectedState

    def call(self, cmd, callback=None, **args):
        rid = next(self.ids)
        if callback:
            self.callbacks[rid] = callback
        self.sock.write((json.dumps({"id": rid, "cmd": cmd, "args": args}) + "\n").encode())
        return rid

    def _read(self):
        self.buf += bytes(self.sock.readAll())
        if b"\n" not in self.buf:
            return
        *lines, self.buf = self.buf.split(b"\n")      # one split: a large burst is not copied once per line
        heads = [i for i, ln in enumerate(lines) if ln.startswith(b'{"event": "head"')]
        stale = set(heads[:-1])                        # only the newest head position matters for drawing
        for i, line in enumerate(lines):
            if i in stale:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("event") == "reply" and ev.get("id") in self.callbacks:
                self.callbacks.pop(ev["id"])(ev)
            self.event.emit(ev)
