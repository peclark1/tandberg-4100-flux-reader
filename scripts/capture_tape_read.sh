#!/bin/bash
# Capture flux for a whole tape read with the FX2 (fx2lafw) analyser, starting the read only once the
# capture is confirmed streaming.
#
#   usage: scripts/capture_tape_read.sh OUT.bin [TAPE_DEVICE]
#   env:   RATE=24m (try 16m if the analyser keeps aborting)   BS=10240 (dd block size)
#          MAXSECS=600 (safety stop)   CHANNELS=D0,D1,D2,D3,D4
#          MODE=continuous (default) | time  (time = fixed --time MAXSECS capture, stopped early when dd ends)
#
# Order of events:
#   1. sudo -v (password asked now, not mid-capture), rewind the tape - BOT before anything is captured
#   2. a 1 s throw-away capture to wake the analyser / USB
#   3. start the real capture (--continuous); if sigrok exits within 2 s ("Device only sent N samples"),
#      retry, up to 5 times
#   4. dd the tape to OUT.read (the drive starts reading at BOT, so block 1 is in the capture)
#   5. 1 s after dd finishes, stop the capture with SIGINT (sigrok closes the file cleanly)
#
# Wiring as in docs/FIRST_CAPTURE.md: D0 pin5 RPLSTST, D1 pin6, D2 pin7 RCLK, D3 pin8, D4 pin10, GND pin12.
# Decode:  python3 -m qicflux run OUT.bin --samplerate 24e6 --channel 0 --edges rising --format qic150 -o OUT.tap
# 24 MHz writes ~24 MB/s: put OUT.bin on a fast local disk (or /dev/shm if there is enough RAM).
set -u
OUT=${1:?usage: $0 OUT.bin [TAPE_DEVICE]}
TAPE=${2:-/dev/nst0}
MODE=${MODE:-continuous}
RATE=${RATE:-24m}; BS=${BS:-10240}; MAXSECS=${MAXSECS:-600}; CHANNELS=${CHANNELS:-D0,D1,D2,D3,D4}
READ_OUT="${OUT%.bin}.read"
LOG="${OUT%.bin}.sigrok.log"

SUDO=""
[ -r "$TAPE" ] || SUDO=sudo
[ -n "$SUDO" ] && { sudo -v || exit 1; }

echo "== rewinding $TAPE"
$SUDO mt -f "$TAPE" rewind || { echo "rewind failed"; exit 1; }

echo "== waking analyser"
sigrok-cli -d fx2lafw --config samplerate="$RATE" --samples 1m -O binary -o /dev/null >/dev/null 2>&1

SPID=""
for try in 1 2 3 4 5; do
    rm -f "$OUT"
    if [ "$MODE" = time ]; then LIM="--time ${MAXSECS}s"; else LIM="--continuous"; fi
    sigrok-cli -d fx2lafw --config samplerate="$RATE" --channels "$CHANNELS" $LIM \
               -O binary -o "$OUT" >"$LOG" 2>&1 &
    SPID=$!
    sleep 2
    if kill -0 "$SPID" 2>/dev/null; then
        echo "== capture streaming (try $try, pid $SPID)"
        break
    fi
    wait "$SPID"; RC=$?
    echo "   capture stopped early (try $try, exit $RC, $(stat -c %s "$OUT" 2>/dev/null || echo 0) bytes):"
    sed 's/^/      | /' "$LOG"
    SPID=""
    sleep 1
done
[ -n "$SPID" ] || { echo "analyser would not stream - try RATE=16m, another USB port, or replug it"; exit 1; }

# safety stop in case dd hangs
( sleep "$MAXSECS"; kill -INT "$SPID" 2>/dev/null ) &
WATCHDOG=$!

echo "== reading tape -> $READ_OUT"
T0=$(date +%s.%N)
$SUDO dd if="$TAPE" of="$READ_OUT" bs="$BS" status=progress
DDRC=$?
T1=$(date +%s.%N)
sleep 1

if kill -0 "$SPID" 2>/dev/null; then
    kill -INT "$SPID"; wait "$SPID" 2>/dev/null
    STATUS="ran for the whole read"
else
    wait "$SPID" 2>/dev/null
    STATUS="STOPPED BEFORE THE READ ENDED - the end of the read is missing: $(cat "$LOG")"
fi
kill "$WATCHDOG" 2>/dev/null

echo "== dd exit $DDRC, read took $(echo "$T1 - $T0" | bc) s"
echo "== capture $STATUS"
ls -l "$OUT" "$READ_OUT"
[ -n "$SUDO" ] && sudo chown "$(id -u):$(id -g)" "$READ_OUT" 2>/dev/null
sha256sum "$READ_OUT"
