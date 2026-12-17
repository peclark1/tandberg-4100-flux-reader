# Tandberg TDC 4100 raw flux capture and decode — design

Dec 10, 2026 · Peter E. Clark (live version: [Claude Doc](https://claude.ai/artifact/TFn5caZy8L2p34NyTdvGxc))

## Summary

Plan: let the TDC 4100 position the head and run the tape, record its read pulses from the rear service header, and decode them in software to a SIMH `.tap`. **Status (2026-12-10): working end to end on real hardware.** A whole QIC-150 tape captured from header pin 5 with a $10 FX2 analyzer decodes to a SIMH `.tap` byte-identical to the original 2 MB file ([FIRST_CAPTURE.md](FIRST_CAPTURE.md), [showcase report](showcase/flux-capture-report.html)). QIC-525 is covered by synthetic tests only (no QIC-525 media yet).

- **Goal 1 — capture:** every flux transition the read channel sees on each track, including the drive's own re-read passes, at ≥ 24 MHz (Tier 1) or 150 MHz (Tier 2).
- **Goal 2 — decode:** flux → bit cells → GCR → blocks → CRC → frame ECC → logical records → SIMH `.tap`, with unrecoverable records carrying SIMH's error flag.
- **Goal 3 — beyond the drive:** merge several passes per track, recover blocks the firmware gives up on, and later read past end-of-data and off-track (forced-read mode).

## What the board and manuals tell us

Standard SLR mainboard (label: mainboard 4161-2, head 3538-0, sensor board 4157-1, capstan motor 4162-3, stepper 8003-0). The read chain is discrete and probe-able, and the drive exposes read-pulse and read-clock test points on its rear jumper header. Board photos: [`docs/photos/`](photos/).

### Chips identified from the photos

| Part | Marking | Role (from manual + typical use) |
| --- | --- | --- |
| MCU | MC68HC11F1FN4 | All drive control: head stepping, capstan supervision, tape holes, SCSI command handling. Vectors are in flash at $FFD6; its 512-byte EEPROM is remapped to $0E00 (configuration + calibration). |
| Flash | AM29F010-120JC (128 KB PLCC32) | Firmware, TDC 4100 rev 07:08, two 64 KB banks switched by PD5 (READ BUFFER ID 6, 131076 bytes) |
| Main ASIC | Tandberg TDC1011A | SCSI controller, DMA, buffer manager, EDC/ECC, GCR formatter |
| Analog/servo ASIC | Symbios/Tandberg TDC1018A (crystal beside it) | Data separator PLL; capstan servo reference, stepper and write-current control |
| DRAM | Siemens HYB514171BJ-60 (256K×16) | 256 KB data buffer with parity |
| Read channel | NE592, 2× TL714C, 74HCT86, LM358×2, LM393, discrete SOT-23 stages | Preamp/differentiator, AGC, zero-crossing + threshold qualification, edge-to-pulse forming |
| DAC | MC144111DW (quad 6-bit, SPI) | MCU-set analog levels: AGC/threshold ("switchable read threshold"), probably write current |
| Stepper driver | MC1413D (Darlington array) | Head-positioning stepper phases — log head steps here |
| Misc | DM7406M ×3, 74AC05, 78L05/78L08 | Open-collector drivers, local regulators |

### The rear service header is the tap point

Reference manual Figure 4.3 (2×10 rear jumper field):

| Signal | Manual's meaning | Use here |
| --- | --- | --- |
| RPLSTST | Read-pulse test | **Flux tap — confirmed, pin 5.** One ~417 ns pulse per flux reversal, before the PLL |
| RCLK | Read clock from data separator | **Confirmed, pin 7.** ~935 kHz free-running, locks ~1.15–1.2 MHz on QIC-150 |
| RDTST | Read-data test | Validation: the drive's own separated bitstream |
| BITSHITST* | Bit-shift test | Probe; possibly a timing-margin output |
| BRDIN* / BRDOUT* | Serial in/out for the TDT 4120 BIRD test system | 68HC11 SCI — service protocol and bootstrap loading |
| BOOT | — | Probably forces 68HC11 bootstrap mode (load code into RAM over SCI, flash untouched) |
| TEST + SEL0–2 | Power-up test selection | **Never use codes 0, 1, 5 or 6 (burn-in, self-test 2, erase, write+erase) with a source tape** — they write. Wind/rewind (7) is safe. |

Pin numbering used throughout: odd pins on the top row of the drive (1 OUT, 3 IN, 5 RPLSTST, 7 RCLK, 9 key, 11/13/15 SELECT 2/1/0 = SCSI ID, 17 PARITY, 19 TPWR), even pins on the bottom row (2 TEST, 4 ?, 6 BOOT? steady high, 8 bursts during reads, 10 block-valid flag, 12–20 GND). Diagram: [header-pinout.svg](header-pinout.svg); photo: [photos/rear_service_header.jpg](photos/rear_service_header.jpg).

### Firmware and drive dump

Details: [DRIVE_DUMP_ANALYSIS.md](DRIVE_DUMP_ANALYSIS.md).

- **Dumps archived:** [`data/drive/`](../data/drive/) (two full dumps), firmware image in [`data/firmware/`](../data/firmware/).
- **The drive runs TDC 4100 firmware rev 07:08** (INQUIRY `=07:`, built 05.31.95), serial SN41413055. The earlier `tdc4100-0801.bin` is a different TDC 4200-labelled image whose CRC does not verify — do not flash it.
- **Firmware CRC solved:** CRC-32 poly 0x140A0445, preset ones, MSB-first, no inversion, over 131,072 bytes — the QIC-525 block CRC (`tools/fwcrc.py`).
- **Memory map:** registers $0000–$005F, internal RAM $0060–$03FF, ASIC I/O $0800, EEPROM $0E00–$0FFF, flash $1000–$1FFF and $4000–$FFFF, 8 KB external RAM $2000–$3FFF.
- **Banking:** PD5 = flash A16; far calls via $4C68. Vectors at $FFD6 in both banks, RESET → $410C.
- **EEPROM** holds serial, date and ~74 bytes of 6-bit DAC calibration — drive-unique, keep the backup.
- **Service port live:** SCI 8N1, E/192 baud (19,200 with a 14.7456 MHz crystal); sync byte $8E, 7-command table at bank 1 $1F1D.

## Tape format facts the decoder relies on

All formats: NRZI-recorded 0,2 GCR (4b/5b) — every flux interval is 1, 2 or 3 bit cells.

| Format | Tracks | Speed | 1T | Block | CRC | ECC |
| --- | --- | --- | --- | --- | --- | --- |
| QIC-24 (read only) | 9 | 96 ips | 1042 ns | 512 + 4 address | CRC-16 | none |
| QIC-120 | 15 | 96 ips | 833 ns | 512 + 4 address | CRC-16 | none (vendor variant exists) |
| QIC-150 | 18 | 96 ips | 833 ns | 512 + 4 address | CRC-16 | none (same) |
| QIC-525 | 26 | 120 ips | 417 ns | 1024 + 4 control | CRC-32 | 14 data + 2 ECC blocks / frame |

- **Block:** preamble (run of '1' code bits) → marker `11111 00111` → data → control/address → CRC → postamble; no inter-block gaps. Valid GCR never has > 8 consecutive ones, so "≥ 16 ones then 00111" is an unambiguous sync.
- **GCR:** 0→11001 1→11011 2→10010 3→10011 4→11101 5→10101 6→10110 7→10111 8→11010 9→01001 A→01010 B→01011 C→11110 D→01101 E→01110 F→01111; high nibble first, E9 first.
- **CRC:** QIC-525 x³²+x²⁸+x²⁶+x¹⁹+x¹⁷+x¹⁰+x⁶+x²+1 (0x140A0445); QIC-150 x¹⁶+x¹²+x⁵+1. Preset all ones, over data then control/address, MSB first. Variants auto-detected.
- **QIC-525 control field:** CB3 low nibble = block type; CB2 high nibble = track ÷ 2; 20-bit physical block address that never resets and survives rewrites.
- **QIC-150 address:** byte 0 = track, control nibble, 20-bit block number from 1. Filemarks = data field of the invalid code `00101 00101`.
- **Rewrites** keep their address; first good copy wins. **Serpentine:** even tracks BOT→EOT, odd EOT→BOT; bits arrive in recording order when the drive reads.

## Flux capture hardware

```mermaid
flowchart LR
  subgraph Drive["TDC 4100 mainboard (stock firmware, Mode A)"]
    H[Read head] --> RC["Read chain<br/>NE592, TL714C, XOR"] --> DS["Data separator<br/>TDC1018A PLL"] --> F["Formatter, SCSI<br/>TDC1011A, 68HC11"]
  end
  RC -- "RPLSTST (flux)" --> P["Probe board<br/>74LVC2G17 @ 3.3 V<br/>optional toggle FF"]
  DS -. "RCLK, RDTST (cross-check)" .-> P
  P --> C["Capturer<br/>Tier 1: FX2 24 MHz<br/>Tier 2: Teensy 4.1 150 MHz"]
  C -- USB --> PC["Host PC<br/>qicflux → .tap<br/>passive_read.sh"]
  PC -- "SCSI READ" --> F
```

### Tap points, in order of preference

1. **RPLSTST on the rear header** (no soldering). Confirm with a scope while reading a known-good QIC-150 tape: spacing clusters at ~833 / 1667 / 2500 ns. Measure pulse width.
2. **Fallback:** TL714C comparator output or the 74HCT86 XOR output feeding TDC1018A; 220 Ω series resistor at the pad.
3. **Validation channels:** RCLK + RDTST, the four MC1413D input phases, tape-hole sensor, write-gate (safety alarm — must never go active).
4. **Future:** NE592 differential output into a ≥ 20 MS/s ADC for software peak detection.

### Probe board (both tiers)

- 74LVC2G17 Schmitt buffers at **3.3 V** from the capturer (5 V-tolerant inputs).
- 100 Ω series at inputs, 33 Ω source termination at outputs; < 15 cm twisted pairs; common ground with the service-header GND.
- **Pulse stretcher option:** if RPLSTST pulses are < ~60 ns, a 74LVC1G80/74 toggle flip-flop turns each pulse into a level change; capture both edges (`--edges both`).
- Raw/toggled jumper per channel; LED on the write-gate channel.

### Tier 1 — FX2LP analyzer at 24 MHz (~$10)

Dmitry Brant's hardware; `tools/sigrok_capture.sh`. (Planned channel use; the wiring actually used is
D0 → pin 5 RPLSTST, D1 → 6, D2 → 7 RCLK, D3 → 8, D4 → 10, GND → 12: see [FIRST_CAPTURE.md](FIRST_CAPTURE.md).) ~10 samples per QIC-525 cell, ~20 per QIC-150 cell. ~24 MB/s → ~2.4 GB per 100 s track, ~60 GB per full QIC-525 tape.

### Tier 2 — Teensy 4.1 timestamp capturer

| Item | Design |
| --- | --- |
| Timebase | QuadTimer1 ch0, 150 MHz IPG clock, 6.67 ns (62 ticks per QIC-525 cell) |
| FLUX input | Pin 10 = QTIMER1_TIMER0, capture both edges |
| Data path | Capture → DMA request → eDMA copies CAPT (u16) into a 256 KB OCRAM ring (8 scatter-gather segments); no per-edge CPU work |
| Wrap handling | BEACON every 200 µs: live counter + 64-bit CPU cycles + edges DMA'd; host unwraps exactly across gaps of any length (tested incl. DMA count races) |
| Aux channels | Pins 2–9, pin-change IRQs stamped with CPU cycles, mapped to flux time via beacons |
| Link | USB 2.0 HS serial; peak 4.8 MB/s, typical ~3 MB/s (~300 MB per QIC-525 track) |
| Host | `tools/qfx_capture.py` → `.qfx` ([format](QFX.md)) |
| Overrun | ~55 ms ring at peak; OVERRUN packet + re-anchor; decoder warns |

Firmware (`firmware/qicflux_t41`) is an **untested reference**; items marked VERIFY are listed in [BRINGUP.md](BRINGUP.md). RP2040/RP2350 rejected (USB FS ~1 MB/s too slow for QIC-525); Greaseweazle rejected (index/revolution oriented, also FS).

## Drive control modes

### Mode A — passive piggyback (stock firmware, now)

1. Cartridge on SAFE. Start the capturer, then `scripts/passive_read.sh /dev/nstN outdir` on a Linux host with a SCSI HBA.
2. The drive does format detection from reference bursts, head positioning, serpentine turnarounds and retries; every pass is captured.
3. Error Recovery page 01h: read retry count 1–24 (default 24); TB = 1 transfers unrecoverable blocks anyway. Each retry stops, backs up (~65 blocks observed) and re-reads — hard on weak tapes and brake bands. `scripts/set_read_retries.sh 1` (not saved) cuts this to one re-read per bad block: [READ_RETRIES.md](READ_RETRIES.md).
4. The drive's own read is saved as the reference for validating the flux decode.

Limits: stops at EOD, follows the firmware's track choice, may abandon a badly damaged track.

### Mode B — forced read (later)

| Route | How | Risk |
| --- | --- | --- |
| B1 Observe | Snapshot READ BUFFER IDs 1–5 during reads to find track/step/head-state variables | None |
| B2 RAM-loaded helper | Service port monitor ([SERVICE_PORT.md](SERVICE_PORT.md)): unlock, poke a routine into RAM, call it — no BOOT pin, flash untouched. Routine runs the tape end to end on a chosen track with the read channel on and no error handling; repeat for several passes | Low; needs the motion/head/read-gate routines or ASIC register map from disassembly |
| B3 Patched firmware | Vendor SCSI command (step to N, run direction D at speed S, read gate on, AGC fixed) via WRITE BUFFER mode 101b | Can brick; needs firmware CRC, EEPROM dump, reflash path for soldered PLCC32 |

`qicflux` accepts `capture.bin:rev` for reverse-direction reads and merges any number of passes.

## Decode pipeline to SIMH .tap

~2× real time (100 s track ≈ 50 s).

```
python3 -m qicflux run trk*.bin --samplerate 24e6 --format qic525 -o tape.tap --report blocks.jsonl --heat
python3 -m qicflux run trk*.qfx --format qic150 --record-size 512 -o tape.tap
python3 -m qicflux analyze trk03.bin --samplerate 24e6 --format qic525 --png trk03.png
python3 -m qicflux run cap.bin --samplerate 24e6 --clocked 1,2 --format qic525 -o drive_view.tap
```

1. **Import** (`fluxio.py`): sigrok binary, `.qfx`, CSV; streamed in chunks.
2. **Clock recovery** (`pll.py`): 1T from the interval histogram, then 1T/2T/3T quantization against a centred 48-interval moving estimate, 3 refinement passes; tracks ±6 % ISV; > 3T flagged.
   **Tracking-PLL retry** (`dpll.py`, numba): every CRC-bad block is re-decoded from its own flux window with a phase/frequency-tracking PLL that rides through short dropouts, at five loop gains.
3. **Sync + GCR + CRC** (`blocks.py`): ≥ 16 ones + `00111`, fixed-length decode, bulk numpy CRC, variant auto-lock.
4. **Merge** (`assemble.py`): first CRC-good copy per physical address across all passes; bad blocks' addresses re-derived from good neighbours in time. **Multi-pass repair:** an address that never read CRC-good is rebuilt by a per-byte vote across all its readings, with disputed bytes searched under the CRC; accepted only if exactly one candidate passes and the false-match odds are ≤ 5 %.
5. **Frame ECC** (`ecc.py`): self-calibrating RS search (16 primitive polys × root offsets × order × CB3 coverage × frame phase) on complete good frames; rebuilds ≤ 2 blocks per frame; CRC-only fallback.
6. **Logical rebuild:** QIC-02 fixed data → `--record-size` records; variable records from partial/end/short block types; filemarks/setmarks → tapemarks; cancel removes preceding filemark; filler/ident/EOR skipped; EOD → end-of-medium.
7. **Unrecoverable data** emitted in place with SIMH class 8; damaged blocks between filemark/filler and filler/end inferred as filler.

Outputs: `tape.tap`, per-block JSONL, per-window heat map CSV. QIC fixed tapes don't record host blocking: use `--record-size 512` unless the SIMH guest expects e.g. `10240` (Unix tar).

## Validation plan and bring-up sequence

The drive can write: make known-content test tapes on scratch cartridges first.

### Already verified (synthetic, `tests/test_roundtrip.py`)

| Test | Result |
| --- | --- |
| QIC-525 fixed, 24 MHz sigrok, 5 damaged blocks | 2 repaired by self-calibrated ECC; 1 uncorrectable frame → 6 bad records flagged |
| + second `.qfx` capture with different damage | Merged output byte-exact |
| QIC-525 variable records (77–5000 B) + filemarks | Byte-exact |
| QIC-525 reverse-direction read (`:rev`) | Byte-exact |
| QIC-150 with filemarks, 5 % jitter | Byte-exact |
| Clocked mode (RCLK + data, QIC-150) | Byte-exact |
| QFX unwrap across 0.9–50 ms gaps + DMA races | 0-tick error |

### Verified on the real drive (QIC-150, 2026-12-10)

| Capture | Result |
| --- | --- |
| 5 s, start of track 0 | 48 blocks, all CRC-good |
| 60 s, 2 MB random file (from block 1369) | 2,730 blocks all CRC-good, byte-identical; dropout block 3865 rebuilt by multi-pass repair |
| Whole tape from BOT, 23.4 s | 4,098 blocks all CRC-good (12 via PLL retry); `.tap` 4,096 records, byte-identical |

Captures, decoded `.tap` files and per-block reports: [`data/`](../data/README.md).

### Bring-up on the real drive

- [x] `scripts/drive_dump.sh` — inquiry, mode pages, READ BUFFER IDs 1–6 (EEPROM vectors, model).
- [x] Scope the rear header during a known-good QIC-150 read: RPLSTST, RCLK, RDTST polarity/levels/pulse width; meter-check bottom row and ground.
- [ ] Write test tapes (scratch QIC-150 and QIC-525): fixed `tar`, variable `dd` sizes 1/77/255/256/1023/1025/5000, filemarks, a setmark if possible. *QIC-150 random 2 MB file done; QIC-525 needs DC6320/DC6525 media.*
- [x] Capture with Tier 1 in Mode A, decode, compare byte-for-byte with source and with the drive's read → QIC-150 CRC variant settled (preset ones); QIC-525 ECC and `--var-count` still need a QIC-525 tape.
- [ ] Cross-check with `--clocked` on RCLK/RDTST.
- [ ] Then real tapes: ≥ 2 passes each, `qicflux run` on all passes, check JSONL for bad addresses.
- [ ] Tier 2: build probe board + Teensy, clear VERIFY items, compare against Tier 1.

## Open questions and risks

| Question | Why it matters | How it gets settled |
| --- | --- | --- |
| Is RPLSTST raw qualified pulses, always enabled, how wide? | Direct capture vs toggle FF; `--edges` | Settled: ~417 ns positive pulses, `--edges rising` |
| QIC-525 ECC parameters | Frame repair | Auto-calibrated; confirm on a test tape |
| Short variable block byte-count location | Exact variable record lengths | Test tape with odd sizes; set `--var-count` (auto is UNVERIFIED) |
| Firmware CRC | Only for Mode B3 | Solved: CRC-32 0x140A0445, preset ones |
| Model | RE accuracy | Resolved: drive is TDC 4100 rev 07:08 |
| Teensy VERIFY items | Tier 2 works at all | BRINGUP.md; Tier 1 fallback |
| Fragile media | Every pass and every retry wears the tape and brake band | Read retries 1 ([READ_RETRIES.md](READ_RETRIES.md)), clean head, capture every pass and decode them together |
| Pins 4 and 8 | Possibly useful diagnostics | Analyzer during reads with errors |

**Safety:** cartridge on SAFE always; never self-test 2 or TEST-jumper erase/write modes with a source tape; keep the write-gate monitor connected and stop if it toggles.

Sources: Tandberg *SLR (TDC 4000) Series Reference Manual*, Aug 97 (430508); Tandberg *TDC 4000 Series SCSI-2 Interface Functional Specifications*, May 97 (423042); board photos and firmware image; [Dmitry Brant, Mini QIC universal reader](https://dmitrybrant.com/2026/11/28/mini-qic-universal-reader).
