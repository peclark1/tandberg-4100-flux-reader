#!/bin/sh
# Tier-1 capture with a $10 FX2LP (fx2lafw) analyser, as in Dmitry Brant's mini-QIC reader.
#   As wired 2026-12-10: D0 = pin 5 RPLSTST (flux), D1 = pin 6, D2 = pin 7 RCLK, D3 = pin 8, D4 = pin 10; GND = pin 12.
#   For a whole tape prefer scripts/capture_tape_read.sh.
# usage: sigrok_capture.sh OUT.bin SECONDS
# 24 MHz gives ~10 samples per QIC-525 bit cell (417 ns) and ~20 per QIC-150 cell (833 ns);
# qicflux decodes this (see tests).  ~24 MB/s, ~2.4 GB per 100 s track - use a fast SSD.
OUT=${1:?output file}; SECS=${2:-120}
exec sigrok-cli -d fx2lafw --config samplerate=24m --channels D0,D1,D2,D3,D4 \
     --time "${SECS}s" -O binary -o "$OUT"
# decode:  python3 -m qicflux run OUT.bin --samplerate 24e6 --channel 0 --format qic525 -o tape.tap
