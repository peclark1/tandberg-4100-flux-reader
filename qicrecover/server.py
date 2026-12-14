"""Engine process: JSON lines over 127.0.0.1. One action runs at a time in a worker thread; events are pushed
to every connected client. If the last client disconnects while the tape is moving, the engine stops it.

    python -m qicrecover.server --sim --project ~/qic-projects/test1 [--port 47401] [--speedup 40]
    python -m qicrecover.server --real --serial /dev/ttyUSB0 --project ~/qic-projects/cart042
"""
from __future__ import annotations

import argparse
import json
import socketserver
import sys
import threading
import traceback

from .drive import DriveError
from .engine import Engine, Interlock, Settings, Stopped

ACTIONS = {"setup", "survey", "make_plan", "run_plan", "export", "jog", "retry", "measure_alignment",
           "manual_reread"}


class Hub:
    def __init__(self, engine_factory):
        self.clients = set()
        self.lock = threading.Lock()
        self.engine: Engine = engine_factory(self.broadcast)
        self.worker = None
        self.running = False

    def broadcast(self, ev):
        line = (json.dumps(ev) + "\n").encode()
        with self.lock:
            dead = []
            for c in self.clients:
                try:
                    c.wfile.write(line)
                    c.wfile.flush()
                except OSError:
                    dead.append(c)
            for c in dead:
                self.clients.discard(c)

    def busy(self):
        return self.running

    def run_action(self, name, args, reply):
        """Run one long action in a worker thread. 'busy' is cleared before the reply is sent, so a client
        may send its next action as soon as it sees the reply."""
        self.running = True

        def work():
            out = None
            try:
                out = {"ok": True, "result": getattr(self.engine, name)(**args)}
            except (Interlock, DriveError) as e:
                self.engine.log(f"{name}: {e}", "error")
                out = {"ok": False, "error": str(e)}
            except Stopped:
                out = {"ok": False, "error": "stopped"}
            except Exception as e:                     # noqa: BLE001
                traceback.print_exc()
                self.engine.log(f"{name} failed: {e}", "error")
                out = {"ok": False, "error": repr(e)}
            finally:
                self.running = False
                self.broadcast({"event": "idle", "summary": self.engine.summary()})
                reply(out or {"ok": False, "error": "internal error"})
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()


class Handler(socketserver.StreamRequestHandler):
    hub: Hub = None

    def handle(self):
        hub = self.hub
        with hub.lock:
            hub.clients.add(self)
        try:
            for raw in self.rfile:
                try:
                    req = json.loads(raw)
                except ValueError:
                    continue
                rid, cmd, args = req.get("id"), req.get("cmd"), req.get("args", {}) or {}

                def reply(obj, rid=rid, cmd=cmd):
                    hub.broadcast({"event": "reply", "id": rid, "cmd": cmd, **obj})

                if cmd == "pause":
                    hub.engine.request_pause()
                    reply({"ok": True})
                elif cmd == "stop":
                    hub.engine.request_stop()
                    reply({"ok": True})
                elif cmd == "status":
                    reply({"ok": True, "result": {"busy": hub.busy(), "summary": hub.engine.summary(),
                                                  "action": hub.engine.action,
                                                  "settings": hub.engine.s.__dict__}})
                elif cmd == "block_info":
                    try:
                        reply({"ok": True, "result": hub.engine.block_info(**args)})
                    except Exception as e:                 # noqa: BLE001
                        reply({"ok": False, "error": repr(e)})
                elif cmd == "activity":
                    reply({"ok": True, "result": hub.engine.act})
                elif cmd == "map":
                    reply({"ok": True, "result": hub.engine.map_data()})
                elif cmd == "settings":
                    for k, v in args.items():
                        if hasattr(hub.engine.s, k):
                            setattr(hub.engine.s, k, type(getattr(hub.engine.s, k))(v))
                    reply({"ok": True, "result": hub.engine.s.__dict__})
                elif cmd in ACTIONS:
                    if hub.busy():
                        reply({"ok": False, "error": "busy - another action is running"})
                    else:
                        hub.run_action(cmd, args, reply)
                elif cmd == "shutdown":
                    hub.engine.request_stop()
                    reply({"ok": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                else:
                    reply({"ok": False, "error": f"unknown command {cmd}"})
        finally:
            with hub.lock:
                hub.clients.discard(self)
                last = not hub.clients
            if last and hub.engine.b.moving():
                hub.engine.log("last client disconnected while the tape was moving - stopping", "warn")
                hub.engine.request_stop()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_backend(a):
    if a.sim:
        from .sim import SimDrive
        return SimDrive(blocks_per_track=a.blocks_per_track, speedup=a.speedup, seed=a.seed,
                        analyzer_dropout=a.dropout, slip_after_passes=a.slip_after, write_offset=a.write_offset)
    from .real import RealDrive
    return RealDrive(port=a.serial, tape=a.tape)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sim", action="store_true", help="simulated drive and cartridge")
    g.add_argument("--real", action="store_true", help="real TDC 4100 (experimental)")
    ap.add_argument("--project", required=True, help="project folder for this cartridge")
    ap.add_argument("--port", type=int, default=47401)
    ap.add_argument("--serial", default="/dev/ttyUSB0")
    ap.add_argument("--tape", default="/dev/nst0")
    ap.add_argument("--speedup", type=float, default=40.0, help="simulator: time acceleration")
    ap.add_argument("--blocks-per-track", type=int, default=6000, help="simulator: cartridge size")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dropout", type=float, default=0.02, help="simulator: analyzer dropout rate")
    ap.add_argument("--slip-after", type=int, default=None, metavar="N",
                    help="simulator: the tape goes slack (and slips) after N motions")
    ap.add_argument("--write-offset", type=int, default=0, metavar="STEPS",
                    help="simulator: tape was written by a drive whose head sat STEPS off centre")
    a = ap.parse_args(argv)
    backend = make_backend(a)
    hub = Hub(lambda emit: Engine(backend, a.project, emit=emit))
    Handler.hub = hub
    with Server(("127.0.0.1", a.port), Handler) as srv:
        print(f"qicrecover engine listening on 127.0.0.1:{a.port} ({'simulator' if a.sim else 'real drive'})",
              flush=True)
        try:
            srv.serve_forever()
        finally:
            hub.engine.request_stop()
            try:
                backend.stop()
            except Exception:                             # noqa: BLE001
                pass


if __name__ == "__main__":
    sys.exit(main())
