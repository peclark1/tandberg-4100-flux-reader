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

The 09:38 seek adds ±73 sixteenths on the write-head path (`$7E` bit 1) depending on the track's parity; the
read path is the 07:08 one. These are in `tools/drive_profiles.py`; `svcport.py` and `qicrecover/real.py`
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

## Still to check on the drive

1. Rear header pins 5 (RPLSTST) and 7 (RCLK) with a scratch QIC-150/120 tape: same pulse train as the 4100?
2. Read speed indices for QIC-150/120 on the SLR5 (`svcport.py speed` after loading a cartridge).
3. Counter `$28B9` counting during motion (`tools/counter_watch.py` on a scratch tape).
4. Head status (`svcport.py head status`) with a cartridge loaded: track table and offset unit.
