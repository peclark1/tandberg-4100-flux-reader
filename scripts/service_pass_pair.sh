#!/bin/bash
# Forward pass, rest, then a reverse pass back over the same stretch - each captured separately.
#
#   usage: scripts/service_pass_pair.sh OUTPREFIX [SECONDS] [REST_SECONDS]     (defaults 8 s, rest 20 s)
#   writes OUTPREFIX_fwd.bin and OUTPREFIX_rev.bin; env PORT, PY, TAPE, RATE as service_motion_capture.sh
#   decode: python3 -m qicflux run P_fwd.bin P_rev.bin:rev --samplerate 16e6 --channel 0 --edges rising --format qic120 -o P.tap
#
# Reverse stops short of BOT: it runs 1 s less than the forward pass.
set -u
P=${1:?usage: $0 OUTPREFIX [SECONDS] [REST_SECONDS]}
SECS=${2:-8}
REST=${3:-20}
HERE=$(dirname "$0")
RSECS=$(( SECS > 2 ? SECS - 1 : 1 ))

END_REWIND=0 "$HERE/service_motion_capture.sh" "${P}_fwd.bin" "$SECS" forward | tee "${P}_fwd.out"
grep -q "result: OK" "${P}_fwd.out" || { echo "forward pass not OK - stopping here (tape left where it is)"; exit 1; }
echo "== resting $REST s"
sleep "$REST"
PRIME=0 START_REWIND=0 "$HERE/service_motion_capture.sh" "${P}_rev.bin" "$RSECS" reverse | tee "${P}_rev.out"
echo "== decode with:"
echo "   python3 -m qicflux run ${P}_fwd.bin ${P}_rev.bin:rev --samplerate 16e6 --channel 0 --edges rising --format qic120 -o ${P}.tap --report ${P}.blocks.jsonl"
