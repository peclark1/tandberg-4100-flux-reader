# Drive dump analysis — TDC 4100 SN41413055 (2026-12-10)

Source: `scripts/drive_dump.sh` run against the drive (inquiry, VPD, log pages, READ BUFFER IDs 1–6).
Both dumps are archived in [`data/drive/`](../data/drive/); the firmware image is also in [`data/firmware/`](../data/firmware/) (see [data/README.md](../data/README.md) for checksums).

## Identity

| Field | Value |
| --- | --- |
| INQUIRY | `TANDBERG  TDC 4100  =07:` (SCSI-2, sequential access, removable, linked commands) |
| Serial (VPD 0x80) | SN41413055 |
| Firmware (READ BUFFER ID 6) | `TANDBERG TDC 4100=07:08 CREATED 053195...` header rev `0708`, product `4100`, `prom_b2.0` |
| Manufacture date (EEPROM) | 12.09.96 |
| Mode pages | 10-byte MODE SENSE rejected (Invalid opcode) — use `sg_modes -6` (script fixed) |

The previously supplied `tdc4100-0801.bin` is a **different image** (product `4200`, rev 08:01, 12.11.96)
whose CRC does **not** verify (`tools/fwcrc.py`). Do not download it to this drive.

## Backup verification

A second dump (same day) returned byte-identical READ BUFFER ID 6 (firmware) and ID 4 (EEPROM); the firmware
CRC verifies on both. RAM and register buffers (IDs 1, 2, 3, 5) differ between dumps, as expected for live state.
Keep the two dumps as the master backup before any firmware or service-port write experiments.

## Mode pages (MODE SENSE(6), defaults confirmed)

| Page | Raw | Meaning |
| --- | --- | --- |
| Header | `63 04 10 08`, density `0F`, block length 0 | medium type 04, buffered mode 1, **WP = 0** (cartridge in drive was not write-protected), density 0Fh (QIC-120), variable block |
| 01h Read-write error recovery | `28 18 … 10` | **TB = 1** (failing block still transferred), EER = 1, PER = 0; **read retries 24**, write retries 16 — good for capture (every retry = another flux pass) but hard on weak tapes; read retries can be lowered to 1 — see [READ_RETRIES.md](READ_RETRIES.md) |
| 02h Disconnect-reconnect | `10 10 …` | buffer full / empty ratios 16 |
| 10h Device configuration | `00 00 14 14 00 00 e0 00 38` | write/read buffer ratios 20, block IDs supported, report setmarks, EOD defined, SEW |
| 11h Medium partition | `01 00 …` | single partition |
| 20h Miscellaneous (Tandberg) | `00 00 18 08 00 00 88 00 00 00` | forced streaming 0, target sense 24, copy threshold 8, auto load, DTM1 = 1, EADS = 1, LED mode 0, PSEW 0, ARD = 0 (all factory defaults) |
| 21h / 22h User pages | all `FF` | unused (10 bytes each, saveable) |

Useful later: page 20h ARD = 1 makes the drive auto-detect the format and block size on load; page 01h read
retry count can be raised/lowered to control how many re-read passes Mode A captures over a bad spot.

## Firmware CRC — solved

`CRC-32, poly 0x140A0445, preset 0xFFFFFFFF, MSB-first, no inversion, over bytes 0–131071, stored big-endian`
(`786AEFA3` for 07:08). This is identical to the QIC-525 block CRC in the reference manual, which
independently validates `qicflux.crc.crc32_qic` on real Tandberg data. `tools/fwcrc.py --fix` re-stamps a
patched image.

## Memory map (68HC11F1)

| CPU address | Contents | Evidence |
| --- | --- | --- |
| $0000–$005F | CPU registers | reset code writes INIT ($103D) = $00, then uses direct-page register stores |
| $0060–$03FF | internal RAM, stack top $0363 | READ BUFFER ID 3 = 928 bytes = $3A0; `LDS #$0363` |
| $0800 | drive-control ASIC registers | `LDX #$0800 ; BSET 3,X ...` |
| $0E00–$0FFF | EEPROM | CONFIG = $0F (EE3–0 = 0, EEON); reset reads `LDX #$0E75` |
| $1000–$1FFF, $4000–$FFFF | flash, banked | CSCTL = $AC (program CS on, 64 KB) |
| $2000–$3FFF | 8 KB external RAM | CSGADR = $20, CSGSIZ = $CB; READ BUFFER ID 5 = 8192 bytes |

**Banking:** PORTD bit 5 (PD5) drives flash A16. Far calls are `LDX #target ; JMP $4C68`; at $4C68 bank 0
has `BSET $08,#$20 ; JSR 0,X ; BSET $08,#$20 ; RTS` and bank 1 has the same with `BCLR`, so the call
flips banks and the return flips back. $FD00–$FFFF is identical in both banks.

**Vectors** ($FFD6–$FFFF, both banks): SCI $4552, SPI $4567, PAI $457C, PAOV $458E, TOF $45A4, TI4O5 $45BD,
TOC4 $45D9, TOC3 $45F5, TOC2 $460A, TOC1 $4623, TIC3 $463F, TIC2 $4658, TIC1 $4671, RTI $468A, IRQ $46A3,
XIRQ $46D6, SWI $46EE, illegal op $4703, COP $470A, clock monitor $4711, **RESET $410C**.
Most are stubs that far-call into the other bank.

## Peripheral setup at the time of the dump

| Register | Value | Meaning |
| --- | --- | --- |
| SCCR2 | $2C | SCI transmitter + receiver + RX interrupt enabled → service port is live |
| SCCR1 | $00 | 8 data bits |
| BAUD | $12 | E ÷ 3 ÷ 4 ÷ 16 = E/192 → 19,200 baud if the crystal is 14.7456 MHz (E = 3.6864 MHz); read the crystal marking to confirm |
| SPCR | $5B | SPI master enabled (MC144111 DAC / ASIC serial control) |
| DDRG / PORTG | $FF / $FF | port G all outputs |
| DDRD / PORTD | $3E / $1B | PD5 output = bank select (0 at dump time → bank 0) |
| TMSK1/TMSK2 | $47 / $C3 | input-capture/output-compare and timer-overflow/RTI interrupts in use (capstan tach, stepper timing) |

## Service port (BIRD) protocol — first look

SCI ISR: bank 1 $1EE6 → receive handler $1E47. Observations:
- Checks SCSR for framing / noise / overrun errors and answers with status bytes ($80, $84, $86, $8F, $94).
- A frame starts with sync byte **$8E**.
- Commands dispatch through a 7-entry table at bank 1 $1F1D (`handler, flags` pairs: $1F97, $1F39, $1FA6,
  $1FAD, $1F9F, $1F6C, $1F41).

**Decoded:** see [SERVICE_PORT.md](SERVICE_PORT.md) — the "7-entry table" is group 2 of 8; the port is a
peek/poke/call debug monitor behind an 8-byte unlock key.

Original plan: disassemble the handlers and the frame parser ($1D71 / $1E0C) to recover command codes. Then talk to
the drive over BRDIN*/BRDOUT* with a TTL USB-UART (check whether the lines are inverted) at the confirmed
baud rate. If the protocol exposes memory read/write or motor/head commands, Mode B ("forced read") can be
driven from the service port without modifying the flash.

## EEPROM ($0E00) contents

- $0E00 `0A`; $0E1E `20 FE`
- $0E20 `A24295  ` (part/assembly code), `07 EB`, `01126`, `TANDBERG TDC 4100`, `SN41413055`, `12.09.96`, `0200010002 00`
- $0EE0–$0F29: 74 bytes, all ≤ $3F — 6-bit values consistent with **MC144111 DAC calibration** (read
  threshold / write current per format or direction). Drive-unique: keep `rb_id4.bin` as a backup.
- $0F36–$0F4D small parameters ($03–$0C); $0F4A `12.09.96`; $0F5D–$0FBF tagged records ($81, $82, $90, $91, $A0–$A2 …)
- $0FFC `A5 5A A5 5A` signature.

## Tools added

- `tools/fwcrc.py` — verify / re-stamp microcode CRC, print header.
- `tools/hc11dis.py` — bank-aware 68HC11 disassembly (capstone), vector listing, memory map in its docstring.
