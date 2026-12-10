#!/bin/sh
# Mode A "piggyback" capture: let the drive read the whole tape normally while the flux capturer
# records.  The drive does the hard parts (reference-burst track finding, head positioning,
# serpentine turnarounds, its own off-track re-read retries) and we keep every flux transition.
# The data the drive returns is saved too, as a reference to validate the flux decode against.
#
# usage: passive_read.sh /dev/nstN OUTDIR       (cartridge write-protected: SAFE position!)
# Start the capturer FIRST (qfx_capture.py or sigrok_capture.sh), then run this.
set -u
TAPE=${1:?/dev/nstN}; OUT=${2:-passive}; mkdir -p "$OUT"
LOG="$OUT/events.log"
ts() { date +%s.%N; }
echo "$(ts) start $TAPE" >> "$LOG"
mt -f "$TAPE" status >> "$LOG" 2>&1
mt -f "$TAPE" rewind;  echo "$(ts) rewound" >> "$LOG"
mt -f "$TAPE" setblk 0 2>/dev/null   # variable-block mode: read whatever record sizes are there
n=0; empty=0
while :; do
  f="$OUT/file$(printf %03d $n).dat"
  echo "$(ts) file $n begin" >> "$LOG"
  # conv=noerror keeps going after an unrecoverable block (drive transfers it anyway: TB=1)
  dd if="$TAPE" of="$f" bs=262144 conv=noerror 2>> "$LOG"
  rc=$?
  sz=$(stat -c %s "$f")
  echo "$(ts) file $n end rc=$rc bytes=$sz" >> "$LOG"
  if [ "$sz" -eq 0 ]; then
    empty=$((empty+1)); rm -f "$f"
    [ $empty -ge 2 ] && break         # two empty reads in a row = end of data (blank check)
  else
    empty=0
  fi
  n=$((n+1))
done
mt -f "$TAPE" status >> "$LOG" 2>&1
mt -f "$TAPE" rewind
echo "$(ts) done, $n files" >> "$LOG"
echo "Drive-read files in $OUT; event timestamps in $LOG (correlate with capture host_time)"
# NOTE fixed-block tapes: if dd reports 'Cannot allocate memory' use: mt setblk 512 and bs=512*N
