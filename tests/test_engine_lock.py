"""Only one engine per project (and per serial port / tape device): 2026-12-29, two windows were open on the
same project and drive, and the drive got reset and rewound."""
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.join(os.path.dirname(__file__), "..")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start(project, *extra):
    return subprocess.Popen([sys.executable, "-m", "qicrecover.server", "--sim", "--project", project,
                             "--port", str(free_port()), *extra], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_second_engine_on_the_same_project_is_refused(tmp_path):
    proj = str(tmp_path / "p")
    a = start(proj)
    try:
        time.sleep(1.5)
        assert a.poll() is None
        b = start(proj)
        out, err = b.communicate(timeout=20)
        assert b.returncode == 3 and "already in use" in err
        c = start(str(tmp_path / "other"))                  # another project is fine
        time.sleep(1.5)
        assert c.poll() is None
        c.terminate()
        c.wait(10)
    finally:
        a.terminate()
        a.wait(10)
    d = start(proj)                                         # the lock goes with the process
    time.sleep(1.5)
    assert d.poll() is None
    d.terminate()
    d.wait(10)


def test_engine_exits_when_its_window_is_gone(tmp_path):
    """--exit-with-parent: a middle process stands in for the window; when it is killed, the engine stops."""
    proj = str(tmp_path / "p")
    port = free_port()
    code = ("import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-m','qicrecover.server','--sim',"
            f"'--project',{proj!r},'--port','{port}','--exit-with-parent']); print(p.pid, flush=True); time.sleep(60)")
    win = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True)
    pid = int(win.stdout.readline())
    time.sleep(1.5)
    win.kill()
    win.wait(5)
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                break
        except ChildProcessError:
            pass
        time.sleep(0.2)
    else:
        os.kill(pid, 9)
        raise AssertionError("engine kept running after its window was killed")
