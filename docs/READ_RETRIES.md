# Limiting the drive's read retries (protecting weak tapes)

**Short answer:** yes, partly. The stock firmware (TDC 4100 rev 07:08) exposes a **Read Retry Count** in the
SCSI Error Recovery mode page (01h). It defaults to 24 and can be lowered to **1**, but not to 0 — the SCSI
spec gives 1..24 as the legal range. So every unrecoverable block still costs one re-read, instead of up
to 24. The setting can be applied *without* saving it, so the drive goes back to factory behaviour at the
next power-up.

## Why it matters

On a read error the drive stops, backs the tape up and re-reads. In the 60 s capture
([FIRST_CAPTURE.md](FIRST_CAPTURE.md)) one dropout at block 3865 cost **5 passes, each backing up to about
block 3800** (≈65 blocks), 18.9 s in all. A tape with many weak blocks in a row turns that into hundreds of
stop/reverse/start cycles: hard on the media, the drive's brake band and especially replacement brake bands.

The flux reader removes most of the reason to retry: `qicflux` recovers blocks the drive can't, from one or
more passes (the tracking-PLL retry, then the multi-pass vote with CRC check). A single drive pass over a bad
block is usually enough raw material.

## What the firmware offers (SCSI-2 spec 423042, §15.3.3 and §7.5)

| Field (page 01h) | Default | Changeable | Notes |
| --- | --- | --- | --- |
| Read Retry Count (byte 3) | 24 | yes, **1..24** | number of re-read attempts per block |
| Write Retry Count (byte 8) | 16 | yes, 1..16 | not relevant to reading |
| TB (Transfer Block) | 1 | no | the failing block's data is still sent to the host |
| EER (Enable Early Recovery) | 1 | no | ECC is used before retries (QIC-525) |
| DCR (Disable Correction) | 0 | yes | **leave 0** — 1 disables ECC and makes the drive *re-read more* |
| PER (Post Error Recovery) | 0 | yes | 1 = report recovered errors as CHECK CONDITION; useful for logging which blocks were retried |
| DTE | 0 | no | |

Current values on this drive (`data/drive/dump2_2026-12-10/mode_pages.txt`): `81 0a 28 18 00 00 00 00 10 00 00 00`
→ TB+EER, 24 read retries, 16 write retries. The same factory defaults sit in the firmware image at file
offset 0x0D63 (and 0x10D63 in the second bank).

Nothing else in the mode pages controls repositioning. The Miscellaneous page (20h) covers auto-load /
auto-retension on insert (Load Function, default 0 = auto load, **no** retension), streaming and tape-map
options; none of them shortens the back-up distance of a retry. Note the drive's read-ahead stops at an
uncorrectable block, so the tape stops there even with retries at 1; the host's next READ restarts it.

## How to set it

```
scripts/set_read_retries.sh show            # current page 01h
scripts/set_read_retries.sh 1               # one re-read per bad block, until power-off / reset
scripts/capture_tape_read.sh ~/cap/tape.bin # (or) RETRIES=1 scripts/capture_tape_read.sh ~/cap/tape.bin
```

`set_read_retries.sh` sends MODE SELECT(6) with **PF=1, SP=0** (not saved) — header `00 00 10 00`
(buffered mode 1, no block descriptor) and page `01 0A 28 NN 00 00 00 00 10 00 00 00`. It prints the page
before and after. It does not touch the EEPROM. The capture script now also runs `dd conv=noerror`, so a bad
block no longer ends the read (set `DDCONV=` to get the old behaviour).

Recommended for archive reads: **retries 1, capture every pass**, then decode all captures together.
Re-run the script after every power cycle.

## Not possible without firmware changes

- **0 retries**, or "skip the block and keep streaming": not offered by the firmware. Confirmed in the
  firmware: the MODE SELECT check for page 01h at bank 0 **$B4B0** rejects a read retry count of 0 or > 24
  (`LDAA 3,X ; BEQ err ; CMPA #24 ; BHI err`), and write retries 0 or > 16 the same way.
- Poking the value in RAM instead: WRITE BUFFER only accepts the data buffer (ID 0) and microcode download, so
  there is no SCSI route to the drive's RAM.
- **Shorter back-up distance** per retry: the reposition length is fixed in firmware.

Both, and the real goal — **several non-stop passes over each track, no retries, every pass captured** —
need control below the SCSI command set. Routes, safest first:

1. **Service port (BRDIN*/BRDOUT*, pins 3/1):** decoded — a peek/poke/call debug monitor with ~70
   implemented commands ([SERVICE_PORT.md](SERVICE_PORT.md)). Next: first contact with a 5 V USB-TTL adapter,
   then identify the drive-function command groups (0–5).
2. **RAM-loaded helper (68HC11 bootstrap):** load a small program into RAM over the service serial line that
   runs the tape end to end on a chosen track with the read channel on and no error handling. Flash untouched.
   Needs the drive-control ASIC register map from disassembly.
3. **Patched firmware:** allow 0 retries, or skip a bad block without stopping. Simplest to describe, highest
   risk.

The decoder already merges any number of passes, so nothing changes on the capture side.

Route 3 would need a patched firmware (design Mode B3: [DESIGN.md](DESIGN.md#drive-control-modes)). The image CRC
is solved (`tools/fwcrc.py`), but flashing stays off the table until there is a tested recovery path for the
soldered AM29F010 flash.

## Still to confirm on the drive

1. `set_read_retries.sh 1` is accepted and `show` reads back `28 01`.
2. Optional: try `PER=1` on a known-weak tape to log which blocks the drive retried.
3. Power-cycle and confirm the value returns to 24 (proves nothing was saved).
