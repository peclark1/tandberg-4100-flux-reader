#!/bin/bash
# Capture flux for a whole tape read with the FX2 (fx2lafw) analyser, starting the read only once the
# capture file is actually growing.
#
#   usage: scripts/capture_tape_read.sh OUT.bin [TAPE_DEVICE]
#   env:   RATE=24m (16m also works)   BS=10240 (dd block size)   MAXSECS=600 (safety stop)
#          CHANNELS=D0,D1,D2,D3,D4
#          RETRIES=N  set the drive's read retry count first (1..24, not saved; see docs/READ_RETRIES.md)
#          DDCONV=noerror (default: dd keeps reading past unrecoverable blocks; set DDCONV= to stop at the first)
#
# Order of events:
#   1. sudo -v (password asked now, not mid-capture), rewind the tape - BOT before anything is captured
#   2. sigrok-cli runs in the FOREGROUND (--continuous), exactly as when run by hand
#   3. a background helper waits until OUT.bin holds > 8 MB (capture streaming), then dd's the tape to OUT.read;
#      if the file never grows within 10 s it stops sigrok and does NOT read the tape
#   4. 1 s after dd finishes the helper sends SIGINT to sigrok, which closes the file cleanly
#
# Wiring as in docs/FIRST_CAPTURE.md: D0 pin5 RPLSTST, D1 pin6, D2 pin7 RCLK, D3 pin8, D4 pin10, GND pin12.
# Decode:  python3 -m qicflux run OUT.bin --samplerate 24e6 --channel 0 --edges rising --format qic150 -o OUT.tap
# 24 MHz writes ~24 MB/s: put OUT.bin on a fast local disk.
set -u
OUT=${1:?usage: $0 OUT.bin [TAPE_DEVICE]}
TAPE=${2:-/dev/nst0}
RATE=${RATE:-24m}; BS=${BS:-10240}; RETRIES=${RETRIES:-}; DDCONV=${DDCONV-noerror}; MAXSECS=${MAXSECS:-600}; CHANNELS=${CHANNELS:-D0,D1,D2,D3,D4}
OUT=$(realpath -m "$OUT")
READ_OUT="${OUT%.bin}.read"
STATE="${OUT%.bin}.state"

SUDO=""
[ -r "$TAPE" ] || SUDO=sudo
[ -n "$SUDO" ] && { sudo -v || exit 1; }

if [ -n "$RETRIES" ]; then
    "$(dirname "$0")/set_read_retries.sh" "$RETRIES" "$TAPE" || { echo "could not set read retries"; exit 1; }
fi

echo "== rewinding $TAPE"
$SUDO mt -f "$TAPE" rewind || { echo "rewind failed"; exit 1; }
rm -f "$OUT" "$READ_OUT" "$STATE"

stop_sigrok() { pkill -INT -f "sigrok-cli .*-o $OUT" 2>/dev/null; }

(
    sz=0
    for i in $(seq 1 50); do
        sz=$(stat -c %s "$OUT" 2>/dev/null || echo 0)
        [ "$sz" -gt 8000000 ] && break
        sleep 0.2
    done
    if [ "$sz" -le 8000000 ]; then
        echo "== capture is not streaming ($sz bytes after 10 s) - tape NOT read" >&2
        echo nocapture > "$STATE"; stop_sigrok; exit 1
    fi
    echo "== capture streaming - reading tape -> $READ_OUT" >&2
    T0=$(date +%s)
    $SUDO dd if="$TAPE" of="$READ_OUT" bs="$BS" status=progress ${DDCONV:+conv=$DDCONV}
    echo "dd=$? secs=$(( $(date +%s) - T0 ))" > "$STATE"
    sleep 1
    stop_sigrok
) &
HELPER=$!

( sleep "$MAXSECS"; echo "== MAXSECS reached, stopping capture" >&2; stop_sigrok ) &
WATCHDOG=$!

sigrok-cli -d fx2lafw --config samplerate="$RATE" --channels "$CHANNELS" --continuous -O binary -o "$OUT"
SRC=$?
pkill -P "$WATCHDOG" 2>/dev/null; kill "$WATCHDOG" 2>/dev/null

if kill -0 "$HELPER" 2>/dev/null; then
    echo "== WARNING: capture stopped (sigrok exit $SRC) while the tape read was still running;"
    echo "   the end of the read is missing from the capture. Waiting for dd to finish..."
fi
wait "$HELPER" 2>/dev/null

echo "== sigrok exit $SRC; $(cat "$STATE" 2>/dev/null)"
ls -l "$OUT" "$READ_OUT" 2>/dev/null
if [ -f "$READ_OUT" ]; then
    [ -n "$SUDO" ] && sudo chown "$(id -u):$(id -g)" "$READ_OUT" 2>/dev/null
    sha256sum "$READ_OUT"
fi
