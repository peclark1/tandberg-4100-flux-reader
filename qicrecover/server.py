"""Engine process: JSON lines over 127.0.0.1. One action runs at a time in a worker thread; events are pushed
to every connected client. If the last client disconnects while the tape is moving, the engine stops it.

    python -m qicrecover.server --sim --project ~/qic-projects/test1 [--port 47401] [--speedup 40]
    python -m qicrecover.server --real --serial /dev/ttyUSB0 --project ~/qic-projects/cart042
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import queue
import socketserver
import sys
import threading
import time
import traceback

from .drive import DriveError
from .engine import Engine, Interlock, Settings, Stopped

DROPPABLE = {"head", "detail"}   # superseded by the next one
BACKLOG = 200                    # queued lines per client before droppable events are skipped

ACTIONS = {"setup", "survey", "make_plan", "run_plan", "export", "jog", "retry", "measure_alignment",
           "manual_reread", "manual_track", "manual_span", "first_look", "move_to"}


class Hub:
    def __init__(self, engine_factory):
        self.clients = set()
        self.lock = threading.Lock()
        self.engine: Engine = engine_factory(self.broadcast)
        self.worker = None
        self.running = False

    def broadcast(self, ev):
        """Queue an event for every client; never blocks. The engine calls this from its motion loop, so a
        blocking write would stall the loop: on 2026-12-27 a GUI that stopped reading for ~10 s filled the
        socket, the engine stalled in a write, and a positioning pass ran past its target to EOT (the STOP
        button would not have been acted on either). Each client has its own writer thread; if one falls
        behind, head/detail updates (superseded by the next one anyway) are dropped for it."""
        line = (json.dumps(ev) + "\n").encode()
        droppable = ev.get("event") in DROPPABLE
        with self.lock:
            for c in list(self.clients):
                q = getattr(c, "outq", None)
                if q is None:
                    continue
                if droppable and q.qsize() > BACKLOG:
                    c.dropped += 1
                    continue
                q.put(line)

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

    def _writer(self):
        while True:
            line = self.outq.get()
            if line is None:
                return
            try:
                self.wfile.write(line)
                self.wfile.flush()
            except OSError:
                with self.hub.lock:
                    self.hub.clients.discard(self)
                return

    def handle(self):
        hub = self.hub
        self.outq = queue.Queue()
        self.dropped = 0
        threading.Thread(target=self._writer, daemon=True).start()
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
                    reply({"ok": True, "result": hub.engine.map_data(**args)})
                elif cmd in ("estimate_read", "ack_condition"):
                    try:
                        reply({"ok": True, "result": getattr(hub.engine, cmd)(**args)})
                    except Exception as e:                 # noqa: BLE001
                        reply({"ok": False, "error": str(e)})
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
            self.outq.put(None)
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
                        analyzer_dropout=a.dropout, slip_after_passes=a.slip_after, write_offset=a.write_offset,
                        head_fouling_after=a.head_fouling)
    from .real import RealDrive
    return RealDrive(port=a.serial, tape=a.tape, rate=a.rate, capture_tmp=a.capture_tmp)


LOCK_EXIT = 3       # exit code: another engine holds the project, the serial port or the tape device


def take_lock(path, what):
    """Exclusive lock held for the life of this engine (released by the OS even if it is killed). 2026-12-29: two
    windows were open on the same project and drive; the drive got reset and rewound."""
    f = open(path, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        holder = f.read().strip() or "another process"
        print(f"{what} is already in use by another qicrecover engine ({holder}). Close the other window first "
              f"(or end that process).", file=sys.stderr, flush=True)
        sys.exit(LOCK_EXIT)
    f.seek(0)
    f.truncate()
    f.write(f"pid {os.getpid()}, started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    f.flush()
    return f


def watch_parent(ppid, shutdown):
    """--exit-with-parent: when the window that started this engine is gone (force-quit), stop the tape and
    shut down instead of running on unseen."""
    def run():
        while True:
            time.sleep(1.0)
            if os.getppid() != ppid:
                print("window gone: stopping the tape and shutting down", file=sys.stderr, flush=True)
                shutdown()
                return
    threading.Thread(target=run, daemon=True).start()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sim", action="store_true", help="simulated drive and cartridge")
    g.add_argument("--real", action="store_true", help="real TDC 4100 (experimental)")
    ap.add_argument("--project", required=True, help="project folder for this cartridge")
    ap.add_argument("--port", type=int, default=47401)
    ap.add_argument("--serial", default="/dev/ttyUSB0")
    ap.add_argument("--tape", default="/dev/nst0")
    ap.add_argument("--rate", default="16m", help="real drive: analyzer sample rate (16m; 12m leaves more USB "
                                                   "headroom if the capture keeps dropping out)")
    ap.add_argument("--capture-tmp", metavar="DIR", help="real drive: write each capture here first (e.g. "
                                                          "/dev/shm, in RAM) and move it into the project after")
    ap.add_argument("--speedup", type=float, default=40.0, help="simulator: time acceleration")
    ap.add_argument("--blocks-per-track", type=int, default=6000, help="simulator: cartridge size")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dropout", type=float, default=0.02, help="simulator: analyzer dropout rate")
    ap.add_argument("--slip-after", type=int, default=None, metavar="N",
                    help="simulator: the tape goes slack (and slips) after N motions")
    ap.add_argument("--head-fouling", type=int, default=None, metavar="N",
                    help="simulator: the head picks up oxide after N passes (timing quality drops everywhere)")
    ap.add_argument("--write-offset", type=int, default=0, metavar="STEPS",
                    help="simulator: tape was written by a drive whose head sat STEPS off centre")
    ap.add_argument("--exit-with-parent", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    os.makedirs(a.project, exist_ok=True)
    locks = [take_lock(os.path.join(a.project, ".engine.lock"), f"project {a.project}")]
    if a.real:
        for dev in (a.serial, a.tape):
            locks.append(take_lock(f"/tmp/qicrecover-{os.path.basename(dev)}.lock", dev))
    backend = make_backend(a)
    hub = Hub(lambda emit: Engine(backend, a.project, emit=emit))
    Handler.hub = hub
    with Server(("127.0.0.1", a.port), Handler) as srv:
        print(f"qicrecover engine listening on 127.0.0.1:{a.port} ({'simulator' if a.sim else 'real drive'})",
              flush=True)
        if a.exit_with_parent:
            def shutdown():
                try:
                    hub.engine.request_stop()
                    backend.stop()
                finally:
                    srv.shutdown()
            watch_parent(os.getppid(), shutdown)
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
