#!/bin/bash
# Head-offset sweep: one forward service-port pass from BOT at each head offset, each captured, with a rest
# between passes. Then decode and compare timing quality:  tools/offset_quality.py OUTDIR
#
#   usage: scripts/offset_sweep.sh OUTDIR [SECONDS] [OFFSETS...]     (default 8 s; offsets 0 4 -4 2 -2 0)
#   env:   PORT, PY, TAPE, RATE as for service_motion_capture.sh; REST=20 (seconds between passes);
#          HEAD_WIDE=1 to allow offsets up to +/-9 (only on a tape with no data on the neighbouring tracks)
#
# Scratch cartridge only, write-protected. Offsets are firmware units ($3714/16 steps; the drive's own read
# retries use -4..+4). The last pass repeats offset 0 to show how repeatable the measurement is.
set -u
OUTDIR=${1:?usage: $0 OUTDIR [SECONDS] [OFFSETS...]}
SECS=${2:-8}
shift $(( $# >= 2 ? 2 : $# ))
OFFSETS=("$@")
[ ${#OFFSETS[@]} -eq 0 ] && OFFSETS=(0 4 -4 2 -2 0)
REST=${REST:-20}
HERE=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$OUTDIR"
sudo -v || exit 1
first=1
i=0
trap 'echo; echo "== sweep cancelled"; exit 130' INT
for off in "${OFFSETS[@]}"; do
    i=$((i + 1))
    [ "$first" = 1 ] || { echo "== rest ${REST} s"; sleep "$REST"; }
    if [ "$off" -lt 0 ]; then tag="m${off#-}"; else tag="p$off"; fi        # no '+' or '-' in file names
    name=$(printf "%s/pass%02d_off_%s.bin" "$OUTDIR" "$i" "$tag")
    echo; echo "######## pass $i: head offset $off ########"
    PRIME=$first HEAD_OFFSET="$off" "$HERE/scripts/service_motion_capture.sh" "$name" "$SECS" forward || {
        echo "== pass $i failed - stopping the sweep"; exit 1; }
    first=0
done
echo; echo "== sweep done; now:  python3 tools/offset_quality.py $OUTDIR"
