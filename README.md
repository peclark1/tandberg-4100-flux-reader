# qicflux — raw flux capture + decode for Tandberg TDC 4100/4200 (QIC-24/120/150/525)

Decodes flux captured from the drive's read channel to SIMH `.tap` images.
Design write-up: [docs/DESIGN.md](docs/DESIGN.md). Board photos: [docs/photos](docs/photos/).

Status: decoder verified on synthetic flux only; capture hardware not yet brought up on a real drive.
The Tandberg firmware image and manuals are referenced but not included (vendor copyright).

Requires Python 3.9+, numpy (numba strongly recommended — the tracking PLL used to retry bad blocks runs ~100× slower without it; matplotlib optional for `analyze --png`, pyserial for the Teensy capture tool, capstone for `tools/hc11dis.py`).

## Layout
| Path | What |
|---|---|
| `qicflux/` | decoder: `fluxio` (sigrok / QFX / CSV import), `pll` (clock recovery), `blocks` (sync, GCR, CRC), `ecc` (self-calibrating RS frame ECC), `assemble` (merge, logical rebuild), `simh` (.tap), `synth` (test generator), `cli` |
| `tests/test_roundtrip.py` | synthetic end-to-end tests — `python3 -m tests.test_roundtrip` |
| `tools/sigrok_capture.sh` | Tier 1 capture with an FX2LP analyser at 24 MHz |
| `tools/qfx_capture.py` | Tier 2 capture from the Teensy firmware |
| `tools/fwcrc.py` | verify / re-stamp the microcode CRC |
| `tools/hc11dis.py` | bank-aware 68HC11 disassembly of the microcode image |
| `firmware/qicflux_t41/` | Teensy 4.1 timestamp capturer (reference; untested — see docs/BRINGUP.md) |
| `scripts/drive_dump.sh` | inquiry, mode pages, READ BUFFER IDs 1–6 (EEPROM, RAM, registers) |
| `scripts/passive_read.sh` | Mode A: drive reads the tape normally while you capture |
| `docs/` | design, bring-up checklist, QFX format, board photos |

## Quick start (Tier 1, Mode A)
```
# terminal 1 – start capture (one file per pass)
tools/sigrok_capture.sh pass1.bin 3000
# terminal 2 – make the drive read everything (cartridge on SAFE)
scripts/passive_read.sh /dev/nst0 pass1_driveread
# decode (several passes merge automatically)
python3 -m qicflux run pass1.bin pass2.bin --samplerate 24e6 --format qic525 -o tape.tap --report blocks.jsonl
```
Formats: `qic24 qic120 qic150 qic525`.  Options: `--edges rising` (pulse tap) / `both` (NRZ or toggled tap),
`--record-size N` for fixed-block data, `--var-count` once confirmed with a test tape, `capture:rev` for
reverse-direction reads, `--clocked CLK,DATA` to decode the drive's own RCLK/RDTST bitstream.

Bad records are written with SIMH error class 8; check `blocks.jsonl` for which physical blocks failed.

## Rear service header pinout

![TDC 4100 rear service header pinout](docs/header-pinout.svg)

Odd pins are the top row on the drive, even pins the bottom row. Pin 5 (RPLSTST, raw flux) and pin 7 (RCLK) are
confirmed with the logic analyzer; pins 4, 8 and 10 were seen but are not yet identified. Never ground TEST (pin 2)
or pin 6 at power-up. Regenerate with `python3 tools/make_pinout_svg.py`.

## Status (2026-12-10)

Verified on real hardware: a 60 s RPLSTST capture of a QIC-150 tape decodes to 2,730 CRC-good blocks, and the
SIMH .tap records are byte-identical to the original file, including a dropout block (3865) that never read
CRC-good on any single pass — recovered by the tracking-PLL retry + multi-pass vote/CRC repair.
See [docs/FIRST_CAPTURE.md](docs/FIRST_CAPTURE.md).
