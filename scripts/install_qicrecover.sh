#!/usr/bin/env bash
# Install the QIC tape recovery app (qicrecover) on Ubuntu/Debian: system packages, a Python venv with the
# right wheels for this CPU, device access, and a `qicrecover` launcher plus a desktop menu entry.
#
#   scripts/install_qicrecover.sh            # asks before anything that needs sudo
#   scripts/install_qicrecover.sh --yes      # no questions
#   scripts/install_qicrecover.sh --no-system   # venv + launcher only (no sudo at all)
#
# Options: --venv DIR (default ~/venvs/qicrecover), --no-system, --no-launcher, --yes.
# Safe to run again: it only adds what is missing, and re-checks everything at the end.
#
# Old CPUs: numpy >= 2.4 and PySide6 >= 6.10 wheels need x86-64-v2 (SSE4.2 + POPCNT) and die with
# "Illegal instruction" / "Incompatible processor" on e.g. a Core 2 Quad. Without those flags the script pins
# numpy<2.4 and PySide6<6.10, and if Qt still does not start, falls back to Ubuntu's own PySide6 packages.
#
# Device access is by group, not by sudo rules: dialout (service-port adapter), tape (/dev/nst0, so mt/dd
# need no sudo), plugdev (FX2 analyzer). Group changes apply after logging out and back in.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
VENV="$HOME/venvs/qicrecover"
SYSTEM=1 LAUNCHER=1 YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --venv) VENV=$2; shift ;;
        --no-system) SYSTEM=0 ;;
        --no-launcher) LAUNCHER=0 ;;
        --yes|-y) YES=1 ;;
        -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 2 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
ask()  { [ "$YES" = 1 ] && return 0; read -r -p "   $* [Y/n] " r; [ -z "$r" ] || [[ "$r" =~ ^[Yy] ]]; }

[ "$(uname -s)" = Linux ] || { echo "This installer is for Linux. On macOS/Windows (simulator only):
  python3 -m venv venv && venv/bin/pip install -r qicrecover/requirements.txt
  venv/bin/python -m qicrecover.gui --sim"; exit 1; }

OLDCPU=${QICRECOVER_OLDCPU:-0}      # =1 forces the old-CPU path (for testing)
if ! grep -qw sse4_2 /proc/cpuinfo || ! grep -qw popcnt /proc/cpuinfo; then
    OLDCPU=1
fi
say "CPU: $(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | xargs)"
[ $OLDCPU = 1 ] && note "no SSE4.2/POPCNT: using numpy<2.4 and PySide6<6.10 (newer wheels need x86-64-v2)" \
                || note "x86-64-v2 or newer: latest wheels"

# ------------------------------------------------------------------------------------------------ system
APT_WANT=(python3-venv sigrok-cli sigrok-firmware-fx2lafw mt-st sg3-utils libxcb-cursor0 fonts-inter fonts-jetbrains-mono)
UDEV_RULE=/etc/udev/rules.d/99-qicrecover-ftdi.rules
if [ $SYSTEM = 1 ]; then
    command -v apt-get >/dev/null || { echo "no apt-get: install ${APT_WANT[*]} yourself, then rerun with --no-system"; exit 1; }
    missing=()
    for p in "${APT_WANT[@]}"; do
        dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed" || missing+=("$p")
    done
    if [ ${#missing[@]} -gt 0 ]; then
        say "system packages missing: ${missing[*]}"
        if ask "install them with sudo apt-get?"; then
            sudo apt-get update -qq
            avail=()
            for p in "${missing[@]}"; do
                if apt-cache show "$p" >/dev/null 2>&1; then avail+=("$p"); else note "not in this release, skipped: $p"; fi
            done
            [ ${#avail[@]} -gt 0 ] && sudo apt-get install -y "${avail[@]}"
        fi
    else
        say "system packages: all present"
    fi

    need=()
    for g in dialout tape plugdev; do
        getent group "$g" >/dev/null || continue
        id -nG "$USER" | tr ' ' '\n' | grep -qx "$g" || need+=("$g")
    done
    if [ ${#need[@]} -gt 0 ]; then
        say "device access: $USER is not in group(s) ${need[*]}"
        note "dialout = service-port adapter, tape = /dev/nst0 (mt/dd without sudo), plugdev = FX2 analyzer"
        if ask "add $USER to them?"; then
            for g in "${need[@]}"; do sudo usermod -aG "$g" "$USER"; done
            note "done - log out and back in (or reboot) for this to take effect"
        fi
    else
        say "device access: groups dialout/tape/plugdev OK"
    fi

    if [ ! -f "$UDEV_RULE" ]; then
        say "FTDI latency timer: 16 ms by default, which slows every service-port exchange"
        if ask "add a udev rule setting it to 1 ms for FTDI adapters ($UDEV_RULE)?"; then
            echo 'ACTION=="add", SUBSYSTEM=="usb-serial", DRIVER=="ftdi_sio", ATTR{latency_timer}="1"' |
                sudo tee "$UDEV_RULE" >/dev/null
            sudo udevadm control --reload-rules
            sudo udevadm trigger --subsystem-match=usb-serial --action=add || true
        fi
    fi
fi

# ------------------------------------------------------------------------------------------------ venv
PY=${PYTHON:-python3}         # PYTHON=... picks another interpreter
command -v $PY >/dev/null || { echo "python3 not found"; exit 1; }
PYV=$($PY -c 'import sys; print("%d.%d" % sys.version_info[:2])')
$PY -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python $PYV is too old (need 3.10+)"; exit 1; }

make_venv() {   # $1 = extra venv flag
    say "creating venv $VENV (Python $PYV${1:+, $1})"
    rm -rf "$VENV"
    $PY -m venv ${1:-} "$VENV"
    "$VENV/bin/pip" install -q --upgrade pip
}
pip_deps() {
    local numpy="numpy"
    [ $OLDCPU = 1 ] && numpy="numpy<2.4"
    say "installing Python packages ($numpy, numba, pyserial)"
    local c; c=$(mktemp); echo "$numpy" > "$c"
    "$VENV/bin/pip" install -q --only-binary=numpy,numba -c "$c" "$numpy" numba pyserial
    rm -f "$c"
}
qt_ok() {
    QT_QPA_PLATFORM=offscreen "$VENV/bin/python" -c '
from PySide6 import QtCore, QtGui, QtWidgets, QtNetwork, QtSvg
app = QtWidgets.QApplication([])
print("   Qt", QtCore.qVersion(), "from", QtCore.__file__)' 2>&1
}
QT_APT=(python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtwidgets python3-pyside6.qtnetwork
        python3-pyside6.qtsvg)
qt_from_apt() {
    if [ $SYSTEM = 0 ]; then
        echo "Qt needs the distribution's PySide6 packages here; rerun without --no-system"; exit 1
    fi
    say "using Ubuntu's PySide6 packages (${QT_APT[*]})"
    ask "install them with sudo apt-get?" || { echo "no usable Qt - stopping"; exit 1; }
    sudo apt-get install -y "${QT_APT[@]}"
    make_venv --system-site-packages     # the venv sees the system PySide6; its own packages still come first
    pip_deps
}

if [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import sys; sys.exit(0)' 2>/dev/null; then
    say "using existing venv $VENV"
else
    make_venv
fi
pip_deps

# PySide6 wheels: >= 6.10 need x86-64-v2; < 6.10 do not support Python 3.14+. So an old CPU with Python
# 3.14 has no usable wheel at all, and only the distribution's own build will run.
if out=$(qt_ok); then
    say "Qt already available"
elif [ $OLDCPU = 1 ] && $PY -c 'import sys; sys.exit(sys.version_info < (3, 14))'; then
    note "old CPU + Python $PYV: no PySide6 wheel can run here (>= 6.10 needs SSE4.2, < 6.10 needs Python < 3.14)"
    qt_from_apt
else
    pyside="PySide6"; [ $OLDCPU = 1 ] && pyside="PySide6<6.10"
    say "installing $pyside from PyPI"
    "$VENV/bin/pip" install -q --only-binary=:all: "$pyside" || note "pip could not install $pyside"
    if ! out=$(qt_ok); then
        echo "$out" | tail -3 | sed 's/^/   /'
        "$VENV/bin/pip" uninstall -q -y PySide6 PySide6-Essentials PySide6-Addons shiboken6 2>/dev/null || true
        qt_from_apt
    fi
fi
out=$(qt_ok) || { echo "$out" | tail -5; echo "Qt does not start - see the messages above"; exit 1; }
echo "$out"

# ------------------------------------------------------------------------------------------------ checks
say "checking the app"
(cd "$REPO" && QT_QPA_PLATFORM=offscreen "$VENV/bin/python" - <<'EOF'
import numpy, numba, serial
from numba import njit
njit(lambda x: x + 1)(1)                      # numba really compiles on this CPU
import qicflux.blocks, qicrecover.engine, qicrecover.real, qicrecover.gui.main
print(f"   numpy {numpy.__version__}, numba {numba.__version__}, pyserial {serial.__version__}: OK")
EOF
)
if [ $SYSTEM = 1 ]; then
    for t in sigrok-cli mt; do command -v $t >/dev/null && note "$t: $(command -v $t)" || note "$t: MISSING"; done
    [ -e /dev/nst0 ] && note "/dev/nst0: $(stat -c '%G %A' /dev/nst0)" || note "/dev/nst0: not present (drive off or not attached)"
    ls /dev/serial/by-id/ 2>/dev/null | sed 's/^/   serial adapter: /' || true
fi

# ------------------------------------------------------------------------------------------------ launcher
if [ $LAUNCHER = 1 ]; then
    mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
    cat > "$HOME/.local/bin/qicrecover" <<EOF
#!/bin/sh
# QIC tape recovery app (installed by $REPO/scripts/install_qicrecover.sh)
PYTHONPATH="$REPO\${PYTHONPATH:+:\$PYTHONPATH}" exec "$VENV/bin/python" -m qicrecover.gui "\$@"
EOF
    chmod +x "$HOME/.local/bin/qicrecover"
    rm -f "$HOME/.local/share/applications/qicrecover-real.desktop"
    for mode in start sim; do
        cat > "$HOME/.local/share/applications/qicrecover-$mode.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=QIC tape recovery$([ $mode = sim ] && echo " (simulator)")
Comment=Recover QIC cartridges with the Tandberg TDC 4100$([ $mode = sim ] && echo " - simulated drive")
Exec=$HOME/.local/bin/qicrecover$([ $mode = sim ] && echo " --sim")
Icon=media-tape
Terminal=false
Categories=Utility;
EOF
    done
    say "installed: $HOME/.local/bin/qicrecover and two menu entries (QIC tape recovery, simulator)"
    case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) note "add ~/.local/bin to PATH, or run it by its full path";; esac
fi

say "done"
note "simulator:  qicrecover --sim"
note "real drive: qicrecover   (a start window asks for the port, tape device and project)"
