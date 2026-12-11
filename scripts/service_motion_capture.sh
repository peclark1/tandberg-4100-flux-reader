#!/bin/bash
# Capture flux while the drive moves the tape under service-port control (no SCSI read):
# rewind -> start analyzer -> once the capture is streaming: unlock, "motion forward", run N seconds,
# "motion stop" -> stop analyzer -> rewind.
#
#   usage: scripts/service_motion_capture.sh OUT.bin [SECONDS]        (default 8 s of tape motion)
#   env:   PORT=/dev/ttyUSB1  PY=~/venvs/tdc/bin/python  TAPE=/dev/nst0  RATE=24m
#
# Safety: use a write-protected scratch cartridge and keep the host away from the drive. The tape only moves
# after the capture file is growing; a stop is always sent on exit (also on Ctrl-C or an error).
set -u
OUT=$(realpath -m "${1:?usage: $0 OUT.bin [SECONDS]}")
SECS=${2:-8}
PORT=${PORT:-/dev/ttyUSB1}
PY=${PY:-$HOME/venvs/tdc/bin/python}
TAPE=${TAPE:-/dev/nst0}
RATE=${RATE:-24m}
HERE=$(cd "$(dirname "$0")/.." && pwd)
SVC="$PY $HERE/tools/svcport.py $PORT"
STATE="${OUT%.bin}.state"
LOG="${OUT%.bin}.log"

sudo -v || exit 1
trap "true" INT          # Ctrl-C stops the analyzer; the script carries on to stop and rewind
lt=/sys/bus/usb-serial/devices/$(basename "$PORT")/latency_timer
[ -e "$lt" ] && echo 1 | sudo tee "$lt" >/dev/null

echo "== unlock service port"
$SVC unlock | tee -a "$LOG" | grep -q "reply 00" || { echo "service port did not unlock - check adapter/port"; exit 1; }
echo "== rewind"
sudo mt -f "$TAPE" rewind || { echo "rewind failed"; exit 1; }

stop_sigrok() { pkill -INT -f "sigrok-cli .*-o $OUT" 2>/dev/null; }

for attempt in 1 2 3; do
    rm -f "$OUT" "$STATE"
    (
        moving=0
        safe_stop() { [ $moving = 1 ] && { echo "== stop"; $SVC motion stop; moving=0; }; }
        trap 'safe_stop; stop_sigrok' EXIT
        sz=0
        for i in $(seq 1 50); do
            sz=$(stat -c %s "$OUT" 2>/dev/null || echo 0)
            [ "$sz" -gt 8000000 ] && break
            sleep 0.2
        done
        if [ "$sz" -le 8000000 ]; then
            echo "== capture not streaming ($sz bytes) - tape NOT moved"; echo nocapture > "$STATE"; exit 1
        fi
        echo "== capture streaming - motion forward for $SECS s"
        moving=1
        r=$($SVC motion forward --yes); echo "   $r"
        case "$r" in *"reply 00"*) ;; *) echo "== forward did not reply 00"; echo badforward > "$STATE"; exit 1;; esac
        sleep "$SECS"
        safe_stop
        echo done > "$STATE"
        sleep 1
    ) &
    HELPER=$!
    sigrok-cli -d fx2lafw --config samplerate="$RATE" --channels D0,D1,D2,D3,D4 --continuous -O binary -o "$OUT"
    SRC=$?
    echo "== analyzer ended (sigrok exit $SRC) after $(( $(stat -c %s "$OUT" 2>/dev/null || echo 0) / ${RATE%m} / 1000000 )) s of samples"
    # if the analyzer stopped on its own while the tape was moving, the helper's trap still sends stop
    stop_sigrok; kill "$HELPER" 2>/dev/null; wait "$HELPER" 2>/dev/null
    st=$(cat "$STATE" 2>/dev/null)
    if [ -z "$st" ] && [ "$(stat -c %s "$OUT" 2>/dev/null || echo 0)" -le 8000000 ]; then st=nocapture; fi
    [ "$st" = nocapture ] && { echo "== analyzer stopped early, retrying ($attempt/3)"; sleep 1; continue; }
    break
done
# belt and braces: make sure the tape is stopped
$SVC motion stop >/dev/null 2>&1

echo "== rewind"
sudo mt -f "$TAPE" rewind
case "$st" in
    done) echo "== result: OK - tape moved $SECS s forward under service control and was captured";;
    nocapture) echo "== result: the analyzer would not keep running (3 tries) - the tape was NOT moved";;
    *) echo "== result: ${st:-interrupted} - the analyzer stopped while the tape was moving, so the tape was stopped early";;
esac
ls -l "$OUT"
