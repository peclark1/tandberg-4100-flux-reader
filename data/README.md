# Data — captures, drive dumps, firmware, decoded outputs (2026-12-10)

Everything here came from one Tandberg TDC 4100 (label TDC 4120, item 9145, serial SN41413055, firmware
rev 07:08) on a Linux host, read with a write-protected QIC-150-class cartridge. Results:
[docs/FIRST_CAPTURE.md](../docs/FIRST_CAPTURE.md).

## captures/ — raw logic-analyzer samples (xz-compressed)

sigrok binary output, **24 MHz, 1 byte per sample, bit n = channel Dn**. Wiring: D0 = pin 5 RPLSTST (flux),
D1 = pin 6, D2 = pin 7 RCLK, D3 = pin 8, D4 = pin 10 (block-valid flag); GND = pin 12.

| File | Uncompressed | What | sha256 of uncompressed |
| --- | --- | --- | --- |
| `2026-12-10_idle_cartridge-in.bin.xz` | 24 MB, 1 s | drive idle, cartridge in | `3372ff95…a3a2` |
| `2026-12-10_idle_cartridge-out.bin.xz` | 24 MB, 1 s | drive idle, no cartridge | `624aeaaa…a3ca` |
| `2026-12-10_read5s_track0.bin.xz` | 120 MB, 5 s | start of track 0 of a short tar test tape (blocks 1–48) | `b1dd7999…5e81` |
| `2026-12-10_60s_2MB_from_block1369.bin.xz` | 1.44 GB, 60 s | 2 MB random file; capture began mid-read (block 1369); includes the block-3865 dropout and the drive's 5 retry passes | `8fcf4c32…4a1c` |
| `2026-12-10_wholetape_2MB_from_BOT.bin.xz` | 600 MB, 25 s | same tape, whole read from BOT with `scripts/capture_tape_read.sh` | `bacce1b6…5160` |

Decode one directly:

```
xz -dc data/captures/2026-12-10_wholetape_2MB_from_BOT.bin.xz > /tmp/whole.bin
python3 -m qicflux run /tmp/whole.bin --samplerate 24e6 --channel 0 --edges rising --format qic150 -o whole.tap
```

## reference/

`test2m.bin` — the 2 MB random file written to the test tape (sha256 `8a5d8f6e…b50f`). The drive's own reads
(`dd` during the 60 s and whole-tape captures) were identical to it, so they are not stored separately.

## decoded/ — qicflux outputs

For each real capture: `.tap` (SIMH), `.blocks.jsonl` (one line per physical block: address, CRC, GCR errors,
cell time, recovery source), `.log` (decoder summary).

| Capture | Blocks | `.tap` | Check |
| --- | --- | --- | --- |
| `read5s_track0` | 48, all CRC-good | 45 records, 0 bad | tar header of `fixed.bin` + its first 22,528 bytes |
| `60s_from_block1369` | 2,730, all CRC-good (block 3865 by multi-pass repair) | 2,728 records, 0 bad, 2 tapemarks | = `test2m.bin` from offset 700,416 |
| `wholetape_from_BOT` | 4,098, all CRC-good | 4,096 records, 0 bad, 2 tapemarks | = `test2m.bin`, byte-identical |

## drive/ — `scripts/drive_dump.sh` output, two dumps the same day

`inquiry.txt`, `serial.txt`, `log_pages.txt`, `mode_pages.txt` (dump 1 used 10-byte MODE SENSE, which the drive
rejects; dump 2 has the pages), and READ BUFFER IDs 1–6:

| ID | Size | Content | Same in both dumps |
| --- | --- | --- | --- |
| 1 | 9,784 | drive state (not yet decoded) | no (live state) |
| 2 | 152 | drive state (not yet decoded) | no |
| 3 | 928 | 68HC11 internal RAM $0060–$03FF | no |
| 4 | 512 | 68HC11F1 EEPROM ($0E00): serial, date 12.09.96, DAC calibration — **drive-unique, keep** | yes (`fd5fc3a4…f2b1`) |
| 5 | 8,192 | external RAM $2000–$3FFF | no |
| 6 | 131,076 | firmware (131,072 + CRC-32 trailer) | yes |

Analysis: [docs/DRIVE_DUMP_ANALYSIS.md](../docs/DRIVE_DUMP_ANALYSIS.md).

## firmware/

| File | sha256 | Notes |
| --- | --- | --- |
| `TDC4100_rev07-08_SN41413055_rbid6.bin` | `9fdaba42…c782` | this drive's firmware (READ BUFFER ID 6, download format). `tools/fwcrc.py` → CRC 786AEFA3, **verifies** |
| `TDC4200-labelled_0801_CORRUPT_do-not-flash.bin` | `10cf1a1d…ed3a` | image from the earlier TDC 4200 damaged by a failed firmware update; product 4200, rev 08:01, 12.11.96. CRC **fails** (calc DDE97ECB, stored 2F46B5FD). Kept for analysis only — **never download it to a drive** |

Dumps of the author's own drives, kept for preservation and analysis. The Tandberg manuals are cited in the docs
but not included.

## ram/ — RAM read through the service port (`tools/svcport.py dump`)

| File | Range | State |
| --- | --- | --- |
| `2026-12-11_ram_internal_idle_notape.bin` | $0060–$03FF (928 B) | powered, idle, no cartridge |
| `2026-12-11_ram_external_idle_notape.bin` | $2000–$3FFF (8 KB) | same |

Compared with the READ BUFFER IDs 3 and 5 of dump 2 (drive in use the day before): 59 internal and 2,570
external bytes differ — the live variables.

`2026-12-11_scsi_steps/` — internal RAM ($0060–$03FF) after: `s1_bot` (tape loaded, at BOT), `s2_fsr100`
(`mt fsr 100`), `s3_read1` (`dd` one block, from the read-ahead buffer), `s4_rewind`. 39 bytes vary; see
docs/SERVICE_PORT.md "RAM variables".

Note: `mt status` reports this test cartridge as density 0x0F (**QIC-120**, 15 tracks). QIC-120 and QIC-150 share
the block format, cell timing and CRC, which is why `--format qic150` decoded it; use `--format qic120` for the
correct track count.
