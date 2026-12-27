#!/usr/bin/env python3
"""Send one command to the running qicrecover engine (the app's own engine process) and follow it.

    python3 tools/engine_cmd.py read-track 1     # one full pass over track 1 in its own direction (a survey
                                                 # of that track again; winds to its start first if needed)
    python3 tools/engine_cmd.py status

The app keeps running and shows everything as usual (it receives the same events). Press STOP TAPE in the app,
or Ctrl-C here, to stop the tape. The engine's port is found from its command line (--port N).
"""
import json
import re
import socket
import subprocess
import sys


def engine_port():
    out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    ports = re.findall(r"qicrecover\.server .*--port (\d+)", out)
    if len(ports) != 1:
        sys.exit(f"expected one running qicrecover engine, found {len(ports)} - is the app open?")
    return int(ports[0])


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if sys.argv[1] == "read-track":
        cmd, args = "survey", {"tracks": [int(sys.argv[2])]}
    elif sys.argv[1] == "status":
        cmd, args = "status", {}
    else:
        sys.exit(__doc__)
    s = socket.create_connection(("127.0.0.1", engine_port()))
    f = s.makefile("rwb")
    f.write((json.dumps({"id": 9001, "cmd": cmd, "args": args}) + "\n").encode())
    f.flush()
    try:
        for raw in f:
            ev = json.loads(raw)
            if ev.get("event") == "log":
                print(ev.get("msg"), flush=True)
            elif ev.get("event") == "reply" and ev.get("id") == 9001:
                if cmd == "status":
                    print(json.dumps(ev.get("result", ev), indent=1)[:3000])
                else:
                    print("finished:", "ok" if ev.get("ok") else ev.get("error"))
                return
    except KeyboardInterrupt:
        f.write((json.dumps({"id": 9002, "cmd": "stop"}) + "\n").encode())
        f.flush()
        print("stop sent")


if __name__ == "__main__":
    main()
