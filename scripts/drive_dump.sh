#!/bin/sh
# Dump everything the TDC 4100/4200 will tell us over SCSI, without touching the tape.
# Needs sg3_utils.  usage: drive_dump.sh /dev/sgN OUTDIR
# READ BUFFER mode 010b buffer IDs (SCSI-2 Functional Spec ch. 20):
#   1 CPU memory (all of 2..5)  2 HW registers (CPU 96, SCSI 16, drive ctl 8, EDC 32)
#   3 internal RAM (928)        4 EEPROM (512 = 68HC11F1 internal EEPROM, holds the vectors at $FFC0)
#   5 external RAM (8192)       6 microcode store (131076 = the image you already have)
set -e
DEV=${1:?/dev/sgN}; OUT=${2:-drive_dump}; mkdir -p "$OUT"
sg_inq "$DEV"                          > "$OUT/inquiry.txt"
sg_inq --page=0x80 "$DEV"              > "$OUT/serial.txt" 2>&1 || true
sg_modes -6 --all "$DEV"               > "$OUT/mode_pages.txt" 2>&1 || true   # drive only supports 6-byte MODE SENSE
sg_logs --all "$DEV"                   > "$OUT/log_pages.txt" 2>&1 || true
for id in 1 2 3 4 5 6; do
  len=$(sg_read_buffer --mode=3 --id=$id "$DEV" 2>/dev/null | awk '/capacity/{print $NF}')
  case $id in 1) len=${len:-9784};; 2) len=${len:-152};; 3) len=${len:-928};; 4) len=${len:-512};;
              5) len=${len:-8192};; 6) len=${len:-131076};; esac
  sg_read_buffer --mode=2 --id=$id --length="$len" --raw "$DEV" > "$OUT/rb_id$id.bin"
  echo "buffer $id: $(wc -c < "$OUT/rb_id$id.bin") bytes"
done
# Snapshot HW registers + internal RAM repeatedly while the drive is doing something interesting
# (e.g. during a read in another terminal) to watch track number / step count variables change:
#   while :; do sg_read_buffer -m 2 -i 1 -l 9784 -r /dev/sgN > snap_$(date +%s.%N).bin; sleep 0.5; done
echo "done -> $OUT"
