# First real flux capture — 2026-12-10

**Result: the qicflux decoder recovers CRC-good QIC blocks from the TDC 4100's RPLSTST test output — and a
whole-tape capture decodes byte-identical to the original file.**

All captures, the reference file and the decoded outputs are in [`data/`](../data/README.md):

| Capture (this doc) | Archived as |
| --- | --- |
| `test.bin`, `test-out.bin` (idle) | `data/captures/2026-12-10_idle_cartridge-{in,out}.bin.xz` |
| `read.bin` (5 s) | `data/captures/2026-12-10_read5s_track0.bin.xz` → `data/decoded/read5s_track0.*` |
| second capture `full.bin` (60 s) | `data/captures/2026-12-10_60s_2MB_from_block1369.bin.xz` → `data/decoded/60s_from_block1369.*` |
| third capture `full.bin` (whole tape) | `data/captures/2026-12-10_wholetape_2MB_from_BOT.bin.xz` → `data/decoded/wholetape_from_BOT.*` |
| original file `test2m.bin` | `data/reference/test2m.bin` (sha256 8a5d8f6e…) |

## Setup
- Drive: TDC 4100 (label TDC 4120), fw 07:08, SCSI ID 2, Linux host, `/dev/nst0`.
- Analyzer: Saleae Logic clone (FX2, USB 0925:3881) via sigrok `fx2lafw`, 24 MHz, direct USB port.
- Wiring (Dupont on the rear service header, pins numbered odd = top row, even = bottom row):

| Analyzer | Wire | Pin | Signal (from captures) |
| --- | --- | --- | --- |
| D0 | yellow | 5 | **RPLSTST — flux pulses (confirmed)** |
| D1 | green | 6 | steady high (likely BOOT input — never ground) |
| D2 | blue | 7 | **RCLK — PLL clock (confirmed)**: free-runs ~934 kHz, locks ~1.15 MHz on QIC-150 data |
| D3 | purple | 8 | narrow pulse bursts during reads; unidentified |
| D4 | white | 10 | drive block-sync / data-valid flag: high exactly while good blocks pass |
| GND | — | 12 | ground |
| — | — | 9 | no pin (key) |

## Captures
- `test.bin` (cartridge in, idle) / `test-out.bin` (no cartridge): pins 5, 8 low; 6, 10 high; pin 7 free-running clock.
- `read.bin` (5 s, `dd` reading a write-protected QIC-120/150 test tape).

## RPLSTST signal character
- Positive pulses, **417 ns wide** (10 samples), one per flux transition.
- Pulse positions quantised to a **4.8 MHz grid (208 ns = ¼ bit cell)** — the drive re-times flux in its
  digital data separator (TDC1018A, 14.4 MHz-class crystal / 3). Timing resolution is therefore ¼ cell, not raw.
- Some 1-sample glitches (likely crosstalk from RCLK on the adjacent wire); harmless to decoding.

## Decode
```
python3 -m qicflux run read.bin --samplerate 24e6 --channel 0 --edges rising --format qic150 -o real150.tap
```
- Bit cell 852 ns (nominal 833 ns, tape ~2 % slow), phase RMS ≈ 0.16 cell, CRC variant `preset1` (manual's).
- Track 0, blocks 1–48 all CRC-good: control blocks at 1, 22, 43; drive rewrites of 8/9, 33/34, 40/41, 47/48
  seen and de-duplicated.
- Output 45 × 512-byte records, 0 bad: a ustar header for `fixed.bin` (131,072 bytes, owner peclark) plus the
  first 22,528 bytes of the file. The drive then decelerated (cell → ~1,010 ns) and repositioned, so the rest
  of the file was outside the 5 s window.

## Decoder fixes from this capture
- Initial bit-cell estimate is now the median of per-window estimates (`pipeline.robust_cell`), so the
  noisy run-in before the first block no longer skews it (was 715 ns, now 852 ns).
- A CRC-bad block with only one good neighbour gets an address only if its own address field agrees —
  junk after end-of-data no longer becomes spurious "bad" records.

## Next (updated after the third capture)
1. ~~Capture a whole file and compare by sha256~~ — done, byte-identical (third capture below).
2. Try a QIC-525 tape (cell 417 ns = 10 samples at 24 MHz; RPLSTST grid would be 104 ns if it scales) — needs
   DC6320/DC6525 media.
3. Add pin 10 as an aux "drive verdict" channel in reports.
4. Real archive tapes with read retries set to 1 ([READ_RETRIES.md](READ_RETRIES.md)).

## Second capture — 2 MB known file (2026-12-10, `full.bin`, 60 s, 24 MHz)

Test: `test2m.bin` (2,097,152 random bytes) written in 512-byte fixed blocks + 2 filemarks; read back with
`dd bs=10240` while capturing (capture started after the read began, so blocks 1–1368 were missed).

| Check | Result |
| --- | --- |
| Drive's own read (`readback.bin`) vs original | **identical** (sha256 8a5d8f6e…), no dd errors, 27.2 s, 77 kB/s |
| Flux decode coverage | blocks 1369–4096 (file offset 700,416 → end) + filemarks at 4097, 4098; none missing |
| Flux decode, CRC-good records (2,727) vs original | **all byte-exact** |
| Block 3865 | physical dropout; drive retried 5 passes (back to block 3800 each time) and succeeded on pass 5 |
| Flux decode of 3865 | CRC-bad on every pass with the run-length decoder (508/512 by vote); **fully recovered** with the tracking PLL + multi-pass CRC repair (see below) |

Lessons:
- The drive's own retries give extra flux passes for free (Mode A works as designed).
- The drive's separator rode through the dropout on pass 5 where qicflux slipped a bit: next decoder improvement
  is a phase-tracking (flywheel) PLL that holds through short dropouts, with block 3865 as the regression case.
- Use `scripts/capture_tape_read.sh`: rewinds first, confirms the analyser is streaming (retries the "Device only sent N samples" early abort), then starts the read, and stops the capture when dd ends.

## Tracking PLL + multi-pass repair (2026-12-10)

New decoder stages, both on by default (`--no-retry`, `--no-multipass` turn them off):

1. **Tracking-PLL retry** (`qicflux/dpll.py`, numba). Every CRC-bad block is re-decoded from its own flux window
   by a phase/frequency-tracking PLL (flywheel: empty cells emit zeros, extra pulses inside a cell are ignored,
   frequency clamped ±25 %), at five loop gains (alpha 0.05→0.3). A CRC pass replaces the block
   (`source: dpll-retry`); otherwise aligned readings with ≤ 5 GCR errors are kept for step 2.
2. **Multi-pass vote + CRC search** (`assemble.multipass_repair`). For an address that never read CRC-good, all
   readings (drive retry passes, other captures, PLL retries) vote per byte. Bytes everyone agrees on are fixed,
   disputed bytes keep the values seen, bytes no two passes agree on try all 256. Combinations are tested using
   CRC linearity; a block is accepted only if **exactly one** combination satisfies the CRC and the expected
   false-match count is ≤ 0.05. Otherwise it stays flagged bad (never guessed).

Results on the same captures:

| Capture | Blocks / CRC-good (before) | After | Notes |
| --- | --- | --- | --- |
| `read.bin` (5 s) | 59 / 54 | 60 / 56 (1 PLL retry) | 48 unique addresses, all good |
| `full.bin` (60 s) | 3191 / 3156 | 3184 / 3166 (11 PLL retries) | 2,730 unique addresses, **all CRC-good** |
| Block 3865 | 508/512 bytes | **recovered**: 5 passes, 3 searched bytes, 2,304 combinations, 1 solution | |

`full.bin` → SIMH .tap: 2,728 records, 0 bad, 2 tapemarks; the concatenated records are **byte-identical** to
`test2m.bin` from offset 700,416 to the end — including block 3865, which the flux reader recovered on its own
from the drive's retry passes. Synthetic regression: `tests/test_multipass.py` (QIC-150 and QIC-525).

## Third capture — whole tape, from BOT (2026-12-10, `scripts/capture_tape_read.sh`)

Rewind, capture confirmed streaming, then `dd bs=10240`: 23.4 s read, 600 MB capture at 24 MHz.

| Check | Result |
| --- | --- |
| Drive's own read | sha256 8a5d8f6e… = original |
| Flux decode | 4,383 block reads, 4,365 CRC-good first time (12 more via tracking-PLL retry); 4,098 unique addresses, all CRC-good |
| SIMH .tap | 4,096 records, 0 bad, 2 tapemarks, 2,097,152 bytes |
| .tap records vs `test2m.bin` | **byte-identical, whole file** |

Decode time 12 s. The full read path — RPLSTST flux → bits → blocks → CRC → SIMH .tap — is verified end to end on
QIC-150 hardware.
