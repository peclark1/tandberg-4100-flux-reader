# qicflux — raw flux capture + decode for the Tandberg TDC 4100 (QIC-24/120/150/525)

Capture the raw read pulses from a Tandberg TDC 4100 QIC tape drive with a cheap USB logic analyzer, and decode
them in software to a SIMH `.tap` image — recovering blocks the drive itself gives up on. Inspired by
[Dmitry Brant's mini-QIC universal reader](https://dmitrybrant.com/2026/11/28/mini-qic-universal-reader).

**Status (2026-12-10): working end to end on real hardware (QIC-150).** A whole tape captured from rear-header
pin 5 at 24 MHz decodes to 4,098 CRC-good blocks and a `.tap` whose 4,096 records are **byte-identical** to the
original 2 MB file. A dropout block that never read cleanly on any single pass was rebuilt from the drive's
retry passes. QIC-525 decoding is tested on synthetic flux only (no QIC-525 cartridge yet).

**2026-12-11: first read pass with no SCSI command** — the drive's service port moved the tape and 1,643
blocks decoded from one continuous, retry-free pass ([docs/SERVICE_PORT.md](docs/SERVICE_PORT.md)).

**2026-12-14: whole tracks, both directions, under app control.** Head seek and head offset through the
service port, full-length forward and reverse passes ended by the drive's own BOT/EOT stop, the position counter
read during motion, and the guided recovery app running a real survey.

**Building your own interface? Start with [docs/BUILDING_AN_INTERFACE.md](docs/BUILDING_AN_INTERFACE.md)**:
hardware hookup, the read recipe, the service-port protocol, key numbers and pitfalls in one place.
**Service-port adapter:** use a plain USB-RS232 (DB9) adapter (here a Gearmo GM-FTDI-LED) with a pull-up and a
diode clamp, or a genuine FTDI USB-TTL cable set to inverted (here a DTECH FT232RL); cheap FT232R
"FTDI" clones (serial `A50285BI`) silently ignore the EEPROM setting that inverts the lines, and CH340/CP2102/
PL2303 adapters cannot invert at all ([wiring](docs/BUILDING_AN_INTERFACE.md#the-service-port-adapter);
[how to tell whether an FT232R adapter is programmable](docs/BUILDING_AN_INTERFACE.md#how-to-tell-whether-an-ft232r-adapter-can-be-programmed)).

- Visual report (flux trace → bits → bytes, pulse timing, tape speed, decoded block): open
  [docs/showcase/flux-capture-report.html](docs/showcase/flux-capture-report.html) after downloading it
  (GitHub shows HTML as source).
- Results and lessons from the real captures: [docs/FIRST_CAPTURE.md](docs/FIRST_CAPTURE.md)
- Design write-up: [docs/DESIGN.md](docs/DESIGN.md) · bring-up: [docs/BRINGUP.md](docs/BRINGUP.md) ·
  drive/firmware analysis: [docs/DRIVE_DUMP_ANALYSIS.md](docs/DRIVE_DUMP_ANALYSIS.md) ·
  protecting weak tapes: [docs/READ_RETRIES.md](docs/READ_RETRIES.md) · read strategy for damaged cartridges:
  [docs/READ_STRATEGY.md](docs/READ_STRATEGY.md) ·
  service port (peek/poke/call monitor): [docs/SERVICE_PORT.md](docs/SERVICE_PORT.md)
- Captures, firmware dumps and decoded outputs: [data/](data/README.md)

## Read strategy for damaged cartridges

![Read strategy](docs/read-strategy.svg)

Survey every track once without stopping, map the damaged regions, then re-read only those, gently.
Details: [docs/READ_STRATEGY.md](docs/READ_STRATEGY.md).

## Guided recovery application (qicrecover)

![qicrecover re-reading damaged regions](docs/recovery-app/rereading.png)

A Qt (PySide6) desktop wizard for Ubuntu, macOS and Windows that walks through the read strategy: setup, a
non-stop survey of every track, a damage map, a re-read plan within a wear budget, and gentle re-reads with rest
periods, with a live activity panel showing each attempt and per-block results. A built-in **simulated drive** behaves like the real TDC 4100, so the app can be used and developed
without hardware: `python -m qicrecover.gui --sim`. Install on Ubuntu with `scripts/install_qicrecover.sh`. Details: [docs/RECOVERY_APP.md](docs/RECOVERY_APP.md).

## Rear service header pinout

![TDC 4100 rear service header pinout](docs/header-pinout.svg)

Odd pins are the top row on the drive, even pins the bottom row. Pin 5 (RPLSTST, raw flux) and pin 7 (RCLK) are
confirmed with the logic analyzer; pins 4, 8 and 10 were seen but are not yet identified. **Never ground TEST
(pin 2) or pin 6 at power-up.** Photo: [docs/photos/rear_service_header.jpg](docs/photos/rear_service_header.jpg).
Regenerate the diagram with `python3 tools/make_pinout_svg.py`.

## Quick start (FX2 analyzer, drive reads the tape normally)

Hardware: any FX2LP "Saleae Logic" clone (8 ch, 24 MHz, `sigrok` fx2lafw driver). D0 → pin 5, GND → pin 12
(optionally D1/D2/D3/D4 → pins 6/7/8/10). Cartridge write-protected (SAFE).

```
# optional, for weak tapes: one re-read per bad block instead of 24 (not saved; see docs/READ_RETRIES.md)
scripts/set_read_retries.sh 1

# rewind, start the capture, read the whole tape with dd, stop the capture when dd ends
scripts/capture_tape_read.sh ~/cap/tape.bin            # writes tape.bin (flux) and tape.read (drive's read)
#   or: RETRIES=1 scripts/capture_tape_read.sh ~/cap/tape.bin

# decode (several captures of the same tape merge automatically)
python3 -m qicflux run ~/cap/tape.bin --samplerate 24e6 --channel 0 --edges rising --format qic150 \
        -o tape.tap --report tape.blocks.jsonl
```

Formats: `qic24 qic120 qic150 qic525`. Options: `--record-size N` for fixed-block data, `--var-count` once
confirmed with a test tape, `capture:rev` for reverse-direction reads, `--clocked CLK,DATA` to decode the drive's
own RCLK/RDTST bitstream, `--no-retry` / `--no-multipass` to turn off the recovery stages.
Bad records are written with SIMH error class 8; `tape.blocks.jsonl` lists every physical block and how it was
recovered (`flux`, `dpll-retry`, `multipass`, `ecc`).

Requires Python 3.9+, numpy, and numba (strongly recommended — the tracking PLL is ~100× slower without it).
Optional: matplotlib (`analyze --png`), pyserial (Teensy capture tool), capstone (`tools/hc11dis.py`),
sg3-utils (drive scripts), sigrok-cli.

## Layout

| Path | What |
|---|---|
| `qicflux/` | decoder: `fluxio` (sigrok / QFX / CSV import), `pll` (clock recovery), `dpll` (tracking PLL), `blocks` (sync, GCR, CRC), `ecc` (self-calibrating RS frame ECC), `assemble` (merge, multi-pass repair, logical rebuild), `simh` (.tap), `synth` (test generator), `cli` |
| `qicrecover/` | guided recovery app: `drive` (backend API), `sim` (simulated drive), `real` (TDC 4100 via service port + FX2 analyzer), `engine` (workflow + interlocks), `server` (JSON-lines engine process), `gui/` (PySide6) |
| `tests/` | `test_roundtrip.py` (synthetic end-to-end, QIC-150 and QIC-525), `test_multipass.py` (multi-pass CRC repair), `test_recover_engine.py` (recovery workflow and interlocks on the simulator) |
| `scripts/capture_tape_read.sh` | whole-tape capture with the FX2 analyzer (rewind → capture streaming → `dd`) |
| `scripts/set_read_retries.sh` | lower the drive's read retry count (MODE SELECT page 01h, not saved) |
| `scripts/drive_dump.sh` | inquiry, mode pages, READ BUFFER IDs 1–6 (firmware, EEPROM, RAM, registers) |
| `scripts/passive_read.sh` | simple drive read for use alongside a manual capture |
| `tools/sigrok_capture.sh`, `tools/qfx_capture.py` | manual capture (FX2 / Teensy) |
| `tools/svcport.py` | service-port client (unlock, peek, dump, verify, motion, speed, head status/offset/seek) |
| `scripts/service_motion_capture.sh`, `scripts/service_pass_pair.sh` | captured passes moved by the service port (no SCSI read, no retries) |
| `scripts/install_qicrecover.sh` | installs the recovery app and its dependencies on Ubuntu/Debian |
| `tools/counter_watch.py`, `tools/capture_soak.py`, `tools/offset_quality.py` | measurement tools: counter in motion, capture soak test, head-offset sweep scoring |
| `tools/fwcrc.py`, `tools/hc11dis.py` | firmware CRC verify/re-stamp; bank-aware 68HC11 disassembly |
| `tools/make_pinout_svg.py` | regenerates `docs/header-pinout.svg` |
| `tools/make_adapter_svgs.py` | regenerates the service-port wiring diagrams (`docs/service-port-*.svg`) |
| `firmware/qicflux_t41/` | Teensy 4.1 timestamp capturer (reference design, untested) |
| `data/` | real captures (xz), drive dumps, firmware images, reference file, decoded `.tap` + reports |
| `docs/ROADMAP.md` | ideas parked for later: inspect-in-place (needs a firmware change), Pico edge capture, 4120 recovery |
| `docs/TAPES.md` | **tape read results**: every cartridge, every run (drive, passes, bad blocks), cross-drive comparisons |
| `docs/` | design, bring-up, capture results, drive analysis, read-retry control, QFX format, photos, showcase |

## Safety rules

- Source cartridges always write-protected (SAFE).
- Never send service-port command `$8C` (keyed firmware loader) or `$C4` (EEPROM write).
- Never move the tape without a running capture; stop it on every exit path.
- Never ground TEST (pin 2) or pin 6 at power-up; never run self-test 2 or the TEST-jumper erase/write codes
  with a source tape in the drive.
- Never download `data/firmware/TDC4200-labelled_0801_CORRUPT_do-not-flash.bin` to a drive (its CRC fails).
- No firmware writes until there is a tested recovery path for the soldered flash.

The Tandberg reference manual (430508, Aug 97) and SCSI-2 specification (423042, May 97) are cited but not
included. The firmware images in `data/firmware/` are dumps from the author's own drives, kept for
preservation and analysis.
