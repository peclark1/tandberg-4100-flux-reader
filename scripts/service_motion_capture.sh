#!/bin/bash
# Capture flux while the drive moves the tape under service-port control (no SCSI read):
# rewind -> start the motion runner (waits) -> start analyzer -> once the capture is streaming, signal "go":
# the runner sends "motion forward", waits N seconds, sends "motion stop" -> stop analyzer -> rewind.
#
#   usage: scripts/service_motion_capture.sh OUT.bin [SECONDS] [forward|reverse]   (default 8 s forward)
#   env:   PORT=/dev/ttyUSB1  PY=~/venvs/tdc/bin/python  TAPE=/dev/nst0  RATE=16m
#          HEAD_OFFSET=N   set the head offset (firmware units, -4..4) after the rewind, check it after the
#                          pass, and put the head back on the track centre at the end
#          HEAD_WIDE=1     allow offsets up to +/-9 (only on a tape with no data on the neighbouring tracks)
#
# No new process starts while the analyzer streams (the FX2 analyzer overflows and quits if the PC stalls).
# Before moving the tape it reads one block over SCSI and rewinds: that sets the motor speed index ($2880) and
# the read channel for the cartridge's format (after a drive power-up they are on other settings).
# Safety: write-protected scratch cartridge, host idle. The tape only moves after the capture is growing; the
# runner always sends stop on exit, and the script sends one more at the end.
set -u
OUT=$(realpath -m "${1:?usage: $0 OUT.bin [SECONDS] [forward|reverse]}")
SECS=${2:-8}
DIR=${3:-forward}
mkdir -p "$(dirname "$OUT")"
PORT=${PORT:-/dev/ttyUSB0}
if [ -z "${PY:-}" ]; then                 # first Python that has the packages: own venv, the app's, system
    for c in "$HOME/venvs/tdc/bin/python" "$HOME/venvs/qicrecover/bin/python" python3; do
        if command -v "$c" >/dev/null && "$c" -c 'import serial, numpy' 2>/dev/null; then PY=$c; break; fi
    done
    PY=${PY:-python3}
fi
TAPE=${TAPE:-/dev/nst0}
RATE=${RATE:-16m}
HEAD_OFFSET=${HEAD_OFFSET:-}
PRIME=${PRIME:-1}            # 1: rewind + one-block SCSI read first (sets speed + read channel)
START_REWIND=${START_REWIND:-1}
END_REWIND=${END_REWIND:-1}       # 24 MHz overflows the FX2 analyzer once the motor starts under service control
HERE=$(cd "$(dirname "$0")/.." && pwd)
SVC="$PY $HERE/tools/svcport.py $PORT"
GO="${OUT%.bin}.go"
RLOG="${OUT%.bin}.runner.log"

sudo -v || exit 1
trap "true" INT          # Ctrl-C stops the analyzer; the script carries on to stop and rewind
lt=/sys/bus/usb-serial/devices/$(basename "$PORT")/latency_timer
[ -e "$lt" ] && echo 1 | sudo tee "$lt" >/dev/null

echo "== unlock service port"
$SVC unlock | grep -q "reply 00" || { echo "service port did not unlock - check adapter/port"; exit 1; }
if [ "$PRIME" = 1 ]; then
    echo "== prime: read one block over SCSI so the drive sets its read speed and read channel for this cartridge"
    sudo mt -f "$TAPE" rewind || { echo "rewind failed"; exit 1; }
    sudo dd if="$TAPE" of=/dev/null bs=512 count=1 2>/dev/null || echo "   (prime read reported an error - continuing)"
fi
if [ "$START_REWIND" = 1 ]; then
    echo "== rewind"
    sudo mt -f "$TAPE" rewind || { echo "rewind failed"; exit 1; }
fi
$SVC speed | sed 's/^/   /'
$SVC speed | grep -q "= \([0-9]\), next start will use (\$2880) = \1$" || \
    { echo "== motor speed index does not match the cartridge - not moving the tape"; exit 1; }
if [ -n "$HEAD_OFFSET" ]; then
    echo "== head offset $HEAD_OFFSET units"
    $SVC head offset "$HEAD_OFFSET" --yes ${HEAD_WIDE:+--wide} > "${OUT%.bin}.head_before.txt" 2>&1
    sed 's/^/   /' "${OUT%.bin}.head_before.txt" | grep -E "stepper|offset \$3711"
    grep -q ": OK$" "${OUT%.bin}.head_before.txt" || { echo "== head offset not confirmed - not moving the tape"; exit 1; }
fi

# Stop the analyzer = this script's own child process named sigrok-cli ($$ is this script's PID, also inside
# the helper subshell). Never match on the output file name: characters such as '+' are pattern syntax there.
stop_sigrok() { pkill -INT -P $$ -x sigrok-cli 2>/dev/null; }
RESULT=nocapture
for attempt in 1 2 3; do
    rm -f "$OUT" "$GO" "$RLOG"
    $SVC motion run "$DIR" "$SECS" "$GO" --yes > "$RLOG" 2>&1 &
    RUNNER=$!
    for i in $(seq 1 40); do grep -q ready "$RLOG" 2>/dev/null && break; sleep 0.1; done
    (
        # wait for 3 s of samples before the runner reopens the serial port (svcport.Port.release:
        # an open DTECH port while the analyzer starts made the capture stop, 2026-12-27)
        sz=0; want=$(( ${RATE%m} * 3000000 ))
        for i in $(seq 1 50); do
            sz=$(stat -c %s "$OUT" 2>/dev/null || echo 0)
            [ "$sz" -gt "$want" ] && break
            sleep 0.2
        done
        [ "$sz" -gt "$want" ] || { stop_sigrok; exit 1; }
        touch "$GO"
        while kill -0 "$RUNNER" 2>/dev/null; do sleep 0.2; done     # runner exits after its stop
        sleep 1
        stop_sigrok
    ) &
    HELPER=$!
    sigrok-cli -d fx2lafw --config samplerate="$RATE" --channels D0,D1,D2,D3,D4 --continuous -O binary -o "$OUT"
    SRC=$?
    kill "$RUNNER" 2>/dev/null; wait "$RUNNER" 2>/dev/null       # SIGTERM -> runner sends stop if moving
    kill "$HELPER" 2>/dev/null; wait "$HELPER" 2>/dev/null
    bytes=$(stat -c %s "$OUT" 2>/dev/null || echo 0)
    echo "== analyzer ended (sigrok exit $SRC) with $(echo "scale=2; $bytes / (${RATE%m} * 1000000)" | bc) s of samples"
    sed 's/^/   runner: /' "$RLOG"
    if [ ! -e "$GO" ]; then echo "== analyzer did not stream - tape not moved, retrying ($attempt/3)"; sleep 1; continue; fi
    if grep -q "^stop (timer): reply 00" "$RLOG"; then RESULT=ok; else RESULT=early; fi
    break
done
$SVC motion stop >/dev/null 2>&1          # belt and braces
if [ -n "$HEAD_OFFSET" ]; then
    echo "== head after the pass (did anything re-seek?)"
    $SVC head status > "${OUT%.bin}.head_after.txt" 2>&1
    sed 's/^/   /' "${OUT%.bin}.head_after.txt" | grep -E "^   track|offset \$3711"
fi
if [ "$END_REWIND" = 1 ]; then echo "== rewind"; sudo mt -f "$TAPE" rewind; fi
if [ -n "$HEAD_OFFSET" ] && [ "$HEAD_OFFSET" != 0 ]; then
    echo "== head back to the track centre"
    $SVC head offset 0 --yes | grep -E "stepper moved"
fi
rm -f "$GO"
case "$RESULT" in
    ok) echo "== result: OK - $DIR for $SECS s under service control, captured";;
    nocapture) echo "== result: the analyzer would not start streaming (3 tries) - the tape was NOT moved";;
    *) echo "== result: the capture ended before the motion finished - see the timings above";;
esac
ls -l "$OUT"
