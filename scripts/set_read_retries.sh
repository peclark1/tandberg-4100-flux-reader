#!/bin/bash
# Set the TDC 4100's read retry count (Error Recovery mode page 01h) to cut down the stop / back up / re-read
# cycles on a weak tape.  NOT saved: the drive returns to its default (24) at the next power-up or reset.
#
#   usage: scripts/set_read_retries.sh N [DEVICE]      N = 1..24 (spec range; 0 is not a legal value)
#          scripts/set_read_retries.sh show [DEVICE]
#   DEVICE defaults to /dev/nst0 (the st device works; /dev/sgN from `lsscsi -g` works too)
#
# Sends MODE SELECT(6), PF=1, SP=0 (do not save) with a 4-byte header (buffered mode 1, no block descriptor)
# and page 01h:  01 0A 28 NN 00 00 00 00 10 00 00 00
#   28 = TB + EER (both fixed at 1 per the SCSI spec), NN = read retries, 10 = write retries (default 16).
# See docs/READ_RETRIES.md.  Needs sg3-utils (sg_raw, sg_modes).
set -eu
N=${1:?usage: $0 N|show [DEVICE]}
DEV=${2:-/dev/nst0}
SUDO=""; [ -w "$DEV" ] && [ "$(id -u)" = 0 ] || SUDO=sudo

show() { echo "== $DEV page 01h (current):"; $SUDO sg_modes -6 -p 1 "$DEV" | sed -n '/error recovery/,$p'; }

if [ "$N" = show ]; then show; exit 0; fi
case "$N" in ''|*[!0-9]*) echo "N must be a number 1..24"; exit 1;; esac
if [ "$N" -lt 1 ] || [ "$N" -gt 24 ]; then echo "N must be 1..24 (the drive's legal range)"; exit 1; fi

F=$(mktemp)
printf '\x00\x00\x10\x00\x01\x0a\x28'"$(printf '\\x%02x' "$N")"'\x00\x00\x00\x00\x10\x00\x00\x00' > "$F"
echo "== before"; show
$SUDO sg_raw -s 16 -i "$F" "$DEV" 15 10 00 00 10 00
rm -f "$F"
echo "== after"; show
echo "Read retry count is now $N until the next power cycle or SCSI reset (not saved)."
