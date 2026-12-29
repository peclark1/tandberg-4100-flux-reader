# Tandberg SLR5 4.0/8.0GB (firmware 09:38) as a capture drive

Goal: use an SLR5 in place of the TDC 4100 for the QIC-120/150 cartridges this project recovers. The decoder,
the recovery app and the export do not depend on the drive; what had to be found again is where the SLR5's
firmware keeps the things the app reads and calls through the service port.

## The drive (2026-12-28)

- Rear label: SLR5 4.0/8.0GB, warranty date 3202, basic mech 963562-3, object level ≥3. The rear header has the
  same layout as the TDC 4100's (TEST OUT/IN, TEST CONN., SELECT 2-1-0, PARITY, TPWR, GND).
- SCSI inquiry: `TANDBERG SLR5 4/8GB`, revision `=09:` (the field is 4 bytes; the full string is `=09:38`),
  vendor bytes `CREATED0120202`. SCSI-2, synchronous, serial `SN50377453` (VPD 80h).
- VPD pages: C0h `030001000300A`, C1h `=09:38`, C2h/C4h `08.06.02`, C3h `01.22.02`, 82h `SCSI-2 X3.131-199X`.
- MODE SENSE needs the 6-byte command (`sg_modes -6`). Page 01h: read retry count **24** (`0x18`), write retry
  count 16, TB=1, EER=1, savable - the same control `RealDrive.set_read_retries` uses on the 4100. Block
  descriptor: 512-byte fixed blocks, buffered mode. Vendor pages 20h (`00 00 18 08 00 00 89 40 00 00`), 21h/22h
  (all FF). Log pages 00, 01, 02, 03 (read error counters), 2Eh (TapeAlert), 30h-32h, 36h.

Tandberg's *TDC 4000 Series SCSI-2 Interface Functional Specifications* (May 1997, 423042) covers the SLR5
4.0/8.0GB. From it: QIC-120 and QIC-150 are read and written (QIC-24 is not supported on the SLR5); page 01h read
retry count is changeable, legal 1..24, default 24 (so `set_read_retries(1)` is the lowest setting, as on the
4100); DCR disables ECC (QIC-525 and up only). Page 20h (Miscellaneous) on this drive: byte 8 = `89h` = DTM1,
EADS and FAST set (FAST space mode on; factory default is off); byte 9 = `40h` = LED function 4; load function
0 (auto load); byte 11 = 0, ARD off (no auto read of the first block on insertion). READ BUFFER mode 010b has
buffer IDs 0 data buffer, 1 CPU memory, 2 hardware registers, 3 internal RAM.

## Service port

Same pins (1 drive TX, 3 drive RX), same 19,200 baud, **same unlock key** (`8E 55 00 AA FF 5F A0 93 6C` → `00 00`).
Reset vector `$40F0` in both banks. Flash read through `$D4` peek-with-bank:

| Range | Bank 0 | Bank 1 |
|---|---|---|
| `$1000-$1FFF` | SHA-256 `11419d0e…cdda` | `2960ef18…cf1c` |
| `$4000-$FFFF` | `ab4083ef…c6fb` | `500651ef…5ded` |

`data/firmware/SLR5_rev09-38_SN50377453_cpu.bin` holds them CPU-mapped (bank 1 at +$10000; `$0000-$0FFF`
and `$2000-$3FFF` are not flash and are filled with FF).

Image header (bank 0/1 `$4000`): `TANDBERG TDC 4402=09:38CREATED012202...01.22.02` - internally the SLR5 is a
"TDC 4402", built from the same code base as the TDC 4100's 07:08 (`TANDBERG TDC 4100=07:08CREATED053195...`).
Format names in the image: QIC-525, QIC-1000, QIC-2GB, QIC-5020, QIC-4GB, MCUPDATE, QIC-1050, QIC-2DC, QIC-4DC.
Reset code sets INIT=$00 (registers at `$0000`) and uses the ASIC at **`$0400`** (as the 4120's 08:01; the
4100's 07:08 has it at `$0800`).

### Command table

Dispatcher tables at bank 1 `$5A10` (group pointers) / `$5A20` (entry counts) - in 07:08 they are at `$1F05` /
`$1F15`. Every command the tools use exists with the same argument count and flags: motion `$40` forward,
`$41` reverse, `$42` stop; `$8E`/`$8F` unlock/lock; `$C0` poke (3); `$C1` peek (2); `$D4` peek with bank (3);
`$D7` call with bank and registers (11). Differences from 07:08: new `$2B`, `$AD`, `$AE`, `$F9`, `$FA`, `$FB`;
gone `$A3`, `$A4`, `$A5`, `$AB`, `$D2`, `$D3`, `$ED`, `$EE`, `$F4`. `$8C` (loader) and `$C4` (EEPROM write)
are still there - never send them.

### Addresses (found by matching the 07:08 routines byte for byte)

| | 07:08 (TDC 4100) | 09:38 (SLR5) |
|---|---|---|
| head seek, A = track (bank 1) | `$7ACF` | `$80CE` |
| head offset, A = units (bank 1) | `$7A59` | `$8058` |
| stepper move | `$7830` | `$7E0B` |
| head offset (16-bit, 1/16 step) | `$3711` | `$35B5` |
| last track index (14 QIC-120, 17 QIC-150) | `$3713` | `$35B7` |
| offset unit | `$3714` | `$35B8` |
| write-head offset | `$3715` | `$35B9` |
| track-centre table | `$3719` | `$35BD` |
| stepper now / target | `$2009` / `$36FF` | `$2009` / `$35A3` |
| current track | `$0066` | `$0065` |
| seek-path flags (adjust / remap / head) | `$64` / `$68` b7 / `$7E` | `$63` / `$67` b7 / `$7E` |
| tape position counter (32-bit) | `$3563` | `$28B9` |
| speed for next start / cartridge read speed | `$2880` / `$205E` | `$28BE` / `$2060` |

The 09:38 seek also differs on the read path: the adjustment routine (`$8393`, 07:08's `$7CDD`) is called
whenever `$7E` bit 0 is clear, with no `$63` bit 0 gate. With `$7E` bit 2 set and `$63` bits 0/1 clear (a
loaded QIC-120 cartridge) it puts **even tracks 73/16 steps (~4.6) below and odd tracks 73/16 above the table
value**. Confirmed on the drive (head moves, 2026-12-28): track 0 table 27977 → stepper 1744, +4 units → 1754,
−4 → 1735, track 1 table 27273 → 1709 - all exactly the table + offset ∓ 73 rounding. `svcport.head_status`
models this (`seek_adjust` in the profile); other flag combinations are refused. These are in `tools/drive_profiles.py`; `svcport.py` and `qicrecover/real.py`
pick the profile from the revision at `$4011` (bank 0) after unlocking, and refuse an unknown revision.

## First service-port look with a cartridge (QIC-150 scratch tape, 2026-12-28)

`head status`: last track index 17 (QIC-150), offset unit 38/16 = 2.38 steps (the 4100's QIC-120 value too),
track centres 0:1738 1:1873 2:2010 3:1805 4:1670 5:1942 ... 16:1534 17:1534, head standing at step 2341 (not on
a track: parked after the load), flags `$63`=08 `$67`=00 `$7E`=00. `speed`: `$2060` = 0, `$28BE` = 14 - before
any read; the 4100's indices are 1..6, so the SLR5's speed numbering is checked after a one-block read.
`verify`: reset vectors and both headers match the dump.

After `mt rewind; dd bs=512 count=1; mt rewind` (10.4 s including the load): block read without retries (log
page 03h counters 0), MODE SENSE density code `0Fh` = **QIC-120** with 512-byte blocks, medium type 04h, and
`$2060` = `$28BE` = **12** - the SLR5's speed index for QIC-120 (the 4100 used 5/6). Last track index was 17
before the read; whether it follows the recorded format (14) afterwards is to be checked - `RealDrive.cartridge`
takes the format from it.

## First capture: the SLR5 works as a capture drive (2026-12-28)

Same analyzer wiring as the 4100 (D0 pin 5, D2 pin 7, 16 MHz). Idle: D2 (RCLK) ~1,177 k edges/s (4100: ~935 k);
**D0 (RPLSTST) ~540 k/s with the tape standing still** (4100: ~0) - the SLR5's read channel puts out noise
pulses with no data; the decoder ignores them. While reading, D0 ~770-870 k/s and **D3 (pin 8) is active only
while the drive reads** (~300 k/s; quiet on the 4100) - possibly a read gate, not used yet.

Scratch tape (QIC-120), `mt rewind; dd bs=512 count=2000; mt rewind` under a 30 s capture; the 13 s with the
tape moving decoded with the 4100 settings (`--channel 0 --edges rising --format qic120`; `--edges both`, the
CLI default, finds the blocks but no CRC-good ones): bit cell 825.6 ns (100.9 % of nominal), 2,442 blocks found,
2,433 CRC-good (75 by the tracking-PLL retry), 2,081 unique, 0 bad. **All 2,000 blocks the drive returned over
SCSI are byte-identical to the flux decode.**

## Service-port motion and the counter (2026-12-28, `tools/counter_watch.py --seconds 6`)

Prime: counter at BOT −119 (the 4100's BOT_POS is −120). Forward (`$40`) and reverse (`$41`) both answered `00`
after ~340 ms; the counter `$28B9` rose and fell by ~147 per 0.25 s = **~588 counts/s**, the 4100's rate, every
poll; 6 s forward then reverse brought it back past the start and the drive stopped by itself at BOT (−118).
`$007D` = 12h moving forward, 02h in reverse (bit 4 = direction). Peeks answer in ~32 ms while moving.
One counter peek after the BOT stop took 30.5 s: the motion command had left the port timeout at 15 s, so a
missed reply waited 15 s before the BREAK recovery. Fixed in `RealDrive` (timeout restored after `$40`-`$42`).

## COBOL tape (G0182) survey on the SLR5, tracks 0-2 (2026-12-28)

Project `cobol-slr5-try1`. Setup: the one-block prime read failed with retries at 1 (as on the 4100 with this
cartridge); the app set the start speed to the cartridge's **14** through the service port. Results:

| Track | Direction | Median timing quality | Read / bad |
|---|---|---|---|
| 0 | forward | 23 | 17,188 / 3 |
| 1 | reverse | 2-3 | 3,204 / 14,010 |
| 2 | forward | 17, 11 | 13,417 / 1,390 |

Pass 3 (track 1, reverse, 41 s): bit cell 839 ns (99.3 %, same speed as forward), pin 5 edge rate as on track 0
(~910 k/s), but only 2,629 blocks found where ~10,000 passed the head, and 2,486 of the 2,493 good ones needed the
tracking-PLL retry. **Pin 8 (D3), active through the whole forward track-0 pass (~450 k/s), stayed silent for the
whole reverse pass.** The capture also dropped out three times (after 25-65 s; analyzer and DTECH on separate
controllers, so not the 2026-12-27 shared-port problem).

The service-port motion path is the drive's own (09:38 `$1F89` → `$7660` → `$7757`/`$779E`, step for step the
07:08 code; direction = ASIC `$0416` bit 3 where 07:08 uses PA6). The drive's own read of track 0 put the head at
stepper 1691 = table − 73/16, exactly the app's seek. Open: head offset on the reverse track
(`tools/reverse_offset_sweep.py`), and what pin 8 is.

### Reverse-track offset sweep (2026-12-28, `tools/reverse_offset_sweep.py`, track 1, 8 s each)

| Offset (units) | 0 | +4 | −4 | +2 | −2 | 0 |
|---|---|---|---|---|---|---|
| blocks found | 580 | 584 | 567 | 581 | 623 | 629 |
| median quality | 2.4 | 2.4 | 2.4 | 2.4 | 2.4 | 2.4 |
| pin 8 (k edges/s) | 5-24 | 11-23 | 0 | 23-41 | 29-55 | 39-62 |

Head offset makes no difference (the 4100 read this track at quality ~23 and pin 8 ~250 k/s). Pin 8 is barely
active at any offset. Not a positioning problem.

Speed index: watching the drive read by itself (`tools/head_watch.py`), its forward read attempts on this
cartridge ran at index **12**; 14 appeared only while it repositioned in reverse. The app had set 14 (from
`$2060`) and read track 0 well at 14, but the reverse track may need 12 (or the index may select read-channel
settings, not only speed): `--speeds 12 14` test.

### Speed index: the cause (2026-12-28, `--offsets 0 --speeds 12 14 12 14`, track 1 reverse, 8 s each)

| Pass | speed | blocks | median quality |
|---|---|---|---|
| 1 | 12 | 1,837 | 20.3 |
| 2 | 14 | 659 | 2.3 |
| 3 | 12 | 1,838 | 21.0 |
| 4 | 14 | 639 | 2.3 |

At index 12 the reverse track reads like the 4100 (~20); at 14 it is unreadable. The drive's own read used 12;
`$2060` (14) is not the read speed on 09:38. `RealDrive.prime` now keeps the speed the drive chose for its read
on the SLR5 (`prime_speed="drive"` in the profile) instead of writing `$2060` into `$28BE`. Pin 8 was silent at
12 and active (~40 k/s) at 14, so on the SLR5 it does not mean "data locked"; still unidentified.

## COBOL tape on the SLR5 at the right speed (2026-12-28, project `cobol-slr5-try2`)

(Per-tape results of all runs and drives: [TAPES.md](TAPES.md).)

Setup: "read speed 12, as the drive chose it (cartridge byte: 14)". Survey: track 0 forward quality **44**,
17,191 good; track 1 reverse quality **21**, 17,217 good, 1 bad; track 2 forward quality **48-49**; track 3 no
data (end of recording). The 303 "bad" blocks on track 2 were the gap left by an analyzer dropout; one re-read
filled it. Re-read plan: 6 re-reads, all 100 % good, re-references of −19…+131 counts.

Export of the SLR5 reads alone (`--no-combine`): 49,062 tape blocks, **2 bad (19644, 25743)**, 46,664 records,
138 tapemarks, 23,891,968 bytes - the same layout as the 4100's TRY4 export.
`tools/compare_projects.py` TRY4 (4100, 26 passes) vs cobol-slr5-try2 (SLR5, 12 passes):

| class | blocks |
|---|---|
| same (good on both, identical data) | 49,057 |
| different | **0** |
| only the SLR5 good | 3: 13669, 14673, 21340 |
| only the 4100 good | 0 |
| bad on both | 2: 19644, 25743 |

The SLR5 read block 13669, which no 4100 read had. 19644 and 25743 (track 1, file025 P5728SS1.A01) failed on
both drives and with 31 passes between them - most likely damage on the tape itself. Every block the two drives
both read is byte-identical.

### Reading against the recording direction: no (2026-12-28)

`cobol-slr5-try2` pass 9 (track 1 moved forward, against its direction, captured), decoded as a backwards read
(`:rev`): same bit cell as a normal read (839 ns), 4 block starts found, 0 CRC-good. As on the 4100, the SLR5
reads a track only in its own direction; the app keeps `read_against_direction: False`.

## Still to check on the drive

1. ~~Pins 5/7 carry the same signals~~ (yes). ~~QIC-120 speed index~~ (12). ~~Head status~~ (works).
2. ~~Service-port motion and counter~~ (works, 588 counts/s). Why a peek went unanswered at BOT.
5. Analyzer dropouts with the SLR5 (sigrok-cli ends after 8-65 s, `SR_DF_END`, no USB disconnect in dmesg).
3. ~~Head offset and track seeks~~ (work; ∓73/16 read-path adjustment by track parity). Reverse tracks.
4. A QIC-150 cartridge (speed index, last track 17).
