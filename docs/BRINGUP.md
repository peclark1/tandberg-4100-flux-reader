# Bring-up checklist

![Rear service header pinout](header-pinout.svg)


## Safety
- Cartridge write-protect = SAFE, always.  Never TEST-jumper codes 0, 1, 5, 6 or SEND DIAGNOSTICS self-test 2 with a source tape.
- Keep the write-gate monitor channel wired; abort if it ever changes state.

## 1. Drive interrogation
`scripts/drive_dump.sh /dev/sgN dump/` — keep `rb_id4.bin` (68HC11F1 EEPROM incl. vectors $FFC0-$FFFF) with the flash image for disassembly.

## 2. Service header signals — done (2026-12-10)
Identified with an 8-channel FX2 analyzer at 24 MHz while the drive read a protected QIC-150 tape
(details: [FIRST_CAPTURE.md](FIRST_CAPTURE.md), diagram above):
- **Pin 5 RPLSTST** — the flux tap. Positive ~417 ns pulses, one per flux reversal, on a 208 ns timing grid;
  intervals cluster at ~0.83 / 1.67 / 2.5 µs. Decode with `--edges rising`. No toggle flip-flop needed.
- **Pin 7 RCLK** — drive read clock: free-runs ~935 kHz, locks to the data (~1.15–1.2 MHz on QIC-150).
- Pin 6 steady high (BOOT?) — leave alone. Pin 8 pulse bursts during reads, not identified. Pin 10 high
  while good blocks pass (block-valid flag). Pin 4 not identified. Pin 9 is the key. Even pins 12–20 = GND.
- Wiring used: D0 yellow → 5, D1 green → 6, D2 blue → 7, D3 purple → 8, D4 white → 10, GND → 12.

Capture a whole read with `scripts/capture_tape_read.sh OUT.bin` (rewinds, starts the analyzer, starts `dd`
only once the capture is streaming, stops the capture when `dd` ends). On weak tapes use `RETRIES=1` —
see [READ_RETRIES.md](READ_RETRIES.md).

## 3. Test tapes (scratch cartridges only) — QIC-150 done, QIC-525 pending (no DC6320/DC6525 media yet)
Write known data (fixed tar, variable dd with sizes 1, 77, 255, 256, 1023, 1025, 5000; filemarks), capture, decode, compare.
Record: CRC variant reported, ECC parameters reported, which `--var-count` gives exact sizes.

## 4. Teensy 4.1 firmware — VERIFY items
1. Pin 10 pad mux = ALT1 QTIMER1_TIMER0 (RT1060 RM IOMUXC chapter).
2. IOMUXC_GPR_GPR6 bit selecting QTIMER1 TIMER0 input from pad vs XBAR.
3. `DMAMUX_SOURCE_QTIMER1_READ0` is the capture-read request in Teensyduino's imxrt.h.
4. DMA read of CAPT clears SCTRL[IEF] (if not, captures stop after the first edge — then add a second DMA TCD that writes SCTRL, or use FlexPWM capture with CAPTDE).
5. Feed a known square wave (e.g. another Teensy PWM at 1.2 MHz) and check `qicflux analyze` shows the right period and zero OVERRUN.
6. Run alongside Tier 1 on the same test tape: block lists must agree.
