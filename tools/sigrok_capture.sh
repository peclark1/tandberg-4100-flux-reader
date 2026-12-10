#!/bin/sh
# Tier-1 capture with a $10 FX2LP (fx2lafw) analyser, as in Dmitry Brant's mini-QIC reader.
#   D0 = FLUX (RPLSTST via probe board), D1 = RCLK, D2 = RDTST, D3 = write-gate monitor, D7 = GND ref
# usage: sigrok_capture.sh OUT.bin SECONDS
# 24 MHz gives ~10 samples per QIC-525 bit cell (417 ns) and ~20 per QIC-150 cell (833 ns);
# qicflux decodes this (see tests).  ~24 MB/s, ~2.4 GB per 100 s track - use a fast SSD.
OUT=${1:?output file}; SECS=${2:-120}
exec sigrok-cli -d fx2lafw --config samplerate=24m --channels D0,D1,D2,D3 \
     --time "${SECS}s" -O binary -o "$OUT"
# decode:  python3 -m qicflux run OUT.bin --samplerate 24e6 --channel 0 --format qic525 -o tape.tap
