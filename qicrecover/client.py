"""Minimal blocking client for the engine (tests, scripts). The GUI uses its own Qt socket client."""
import itertools
import json
import socket


class Client:
    def __init__(self, port=47401, host="127.0.0.1", on_event=None):
        self.sock = socket.create_connection((host, port))
        self.f = self.sock.makefile("rwb")
        self.ids = itertools.count(1)
        self.on_event = on_event or (lambda e: None)

    def call(self, cmd, timeout=None, **args):
        rid = next(self.ids)
        self.f.write((json.dumps({"id": rid, "cmd": cmd, "args": args}) + "\n").encode())
        self.f.flush()
        for raw in self.f:
            ev = json.loads(raw)
            if ev.get("event") == "reply" and ev.get("id") == rid:
                return ev
            self.on_event(ev)

    def close(self):
        self.sock.close()
