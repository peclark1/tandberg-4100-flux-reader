# Bring-up checklist

![Rear service header pinout](header-pinout.svg)


## Safety
- Cartridge write-protect = SAFE, always.  Never TEST-jumper codes 0, 1, 5, 6 or SEND DIAGNOSTICS self-test 2 with a source tape.
- Keep the write-gate monitor channel wired; abort if it ever changes state.

## 1. Drive interrogation
`scripts/drive_dump.sh /dev/sgN dump/` — keep `rb_id4.bin` (68HC11F1 EEPROM incl. vectors $FFC0-$FFFF) with the flash image for disassembly.

## 2. Identify the service header signals (scope, drive reading a good QIC-150 tape)
- RPLSTST: expect activity only while reading; intervals cluster at ~833/1667/2500 ns (QIC-150) or 417/833/1250 ns (QIC-525). Note pulse width and polarity. If < 60 ns: fit the toggle flip-flop and use `--edges both`.
- RCLK: continuous ~1.2 MHz (QIC-150) / ~2.4 MHz (QIC-525) while locked.
- RDTST: changes synchronously with RCLK. Try `--clocked 1,2`, with/without `--data-invert` / `--data-nrzi`, until CRCs pass.
- Confirm GND pins and the bottom-row layout with a meter.

## 3. Test tapes (scratch cartridges only)
Write known data (fixed tar, variable dd with sizes 1, 77, 255, 256, 1023, 1025, 5000; filemarks), capture, decode, compare.
Record: CRC variant reported, ECC parameters reported, which `--var-count` gives exact sizes.

## 4. Teensy 4.1 firmware — VERIFY items
1. Pin 10 pad mux = ALT1 QTIMER1_TIMER0 (RT1060 RM IOMUXC chapter).
2. IOMUXC_GPR_GPR6 bit selecting QTIMER1 TIMER0 input from pad vs XBAR.
3. `DMAMUX_SOURCE_QTIMER1_READ0` is the capture-read request in Teensyduino's imxrt.h.
4. DMA read of CAPT clears SCTRL[IEF] (if not, captures stop after the first edge — then add a second DMA TCD that writes SCTRL, or use FlexPWM capture with CAPTDE).
5. Feed a known square wave (e.g. another Teensy PWM at 1.2 MHz) and check `qicflux analyze` shows the right period and zero OVERRUN.
6. Run alongside Tier 1 on the same test tape: block lists must agree.
