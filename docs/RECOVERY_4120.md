# Recovering the bricked TDC 4120 (firmware 08:01)

Status: work in progress (2026-12-28). Nothing has been written to the drive since it was bricked.

## History

The drive is labelled TDC 4120 on its back label and reports itself as `TANDBERG TDC 4100`, revision `0801`.
Its own image header says product 4200. It has a different board revision from the working TDC 4100 (07:08):
the capstan motor connects by flat-flex cable, and on the 4100 by wires on a pin header.

On 2026-11-30, `tdc4100_experiment1.py` did the following:
1. Read the firmware back with READ BUFFER ID 6. Two passes and a live readback were byte-identical: SHA-256
   `10cf1a1d…`, the same file as `data/firmware/TDC4200-labelled_0801_CORRUPT_do-not-flash.bin`. The file name
   is misleading; see below.
2. Patched one byte at file offset 0xA7E3 (`27 0F` → `27 00`) and updated the startup sum at 0xA00.
3. Re-stamped the trailer with the 07:08 CRC rule (`922F5036`).
4. Staged both halves with WRITE BUFFER mode 4, and both read back exactly.
5. Sent mode 5 (save) with the 4-byte trailer. **It timed out after 600 s.** After that the drive did not
   boot.

The trailer rule does not fit 08:01. The drive reports `2F46B5FD` for its own unmodified image, while the
07:08 rule gives `DDE97ECB`. So the 08:01 check is different and still unknown, and the trailer sent was
almost certainly not what the drive expected.

## The 08:01 file is good — it is a container, not a flat flash image

| File offset | Contents | Flash (bank:CPU address) |
| --- | --- | --- |
| 0x0000–0x09FF | header (revision, product) | — |
| 0x0A00–0x0A03 | startup checksum (32-bit byte sum of the four segments below) | 0:$1000 |
| 0x0A04–0x19FF | segment 1 | 0:$1004–$1FFF |
| 0x3A00–0xF9FF | segment 2 | 0:$4000–$FFFF |
| 0x10400–0x113FF | segment 3 | 1:$1000–$1FFF |
| 0x13400–0x1F3FF | segment 4 | 1:$4000–$FFFF |
| 0x20000–0x20003 | trailer (`2F46B5FD`) | — |

Anything not covered is filler (FF or spaces). Re-assembled at those addresses, the reset vector is `$40FD`
in both banks. $FD00–$FFFF and some common code ranges are identical in both banks, and the start-up code
reads sensibly.

The 08:01 board maps its I/O ASIC at **$0400**; 07:08 uses $0800. **So 07:08 firmware must not be put on
this board.**

## Start-up and the BOOTUP\* strap (rear pin 6)

From bank 0, starting at $41DD:
- **EEPROM $0FFE/$0FFF = `A5 5A`:** normal start.
- **Otherwise, ASIC $040E inverted, low nibble = 1** (the straps in their normal state): normal start.
- **Otherwise (pin 6 grounded):** recovery. Interrupts go on, the code calls bank 1 $D80F with code
  `$8B → $F8`, and stays in a loop that blinks the code on the LED and runs pending service-port commands
  (`$1F25`).

Observed on the bricked drive:
- **Pin 6 free:** steady orange LED, and a reset roughly every 5 s.
- **Pin 6 grounded:** LED dark and no resets. The service port answers the unlock (`8E` + key → `00 00`)
  when it is sent within the first moments after power-up. A later byte comes back cut off: `00` read as
  `FC`. After that the port is dead until the next power cycle; even a BREAK gets no reply.
- **Interpretation:** the service-port interrupt code is intact, but the main loop of the recovery state
  runs into damaged flash and eventually kills the port.

## Service port on 08:01

The command tables are at bank 1 $1F64, group counts `38 2C 1C 2C 48 3C 64 6C`. Almost every command
matches 07:08 (docs/SERVICE_PORT.md):
- `$8E` unlock, with the same key.
- `$C1` and `$D4` peek, `$C0` poke.
- `$CA`, `$D6` and `$D7` call.
- `$8C` loader, handler at bank 1 $59B9. It runs immediately inside the interrupt with interrupts off,
  switches the port to **BAUD $01 (115,200)**, and calls the polled loader at bank 1 $17F1.
  - The loader reads 6 header bytes, then that many data bytes, and answers `00`.
  - Each byte goes through $1976, which writes ASIC $0428 (address bits 23..8), $042A (bits 7..0) and $0418
    (data), then waits for $041E bit 0. It stores into the drive's **data buffer**, the same staging buffer
    WRITE BUFFER mode 4 fills. It does not write flash.
  - Header layout as far as decoded: byte 1 = address bits 7..0, bytes 2–3 = address bits 15..8 and
    23..16, bytes 4–6 = count, low byte first. This still needs checking before any use.

Programming the flash from the buffer (the "save" step) is a separate routine, still to be found. It
probably runs from RAM, since code at $2326 and $230D is in the $2000 RAM range.

## Next steps (analysis only, nothing sent to the drive)

1. Find the mode-5 save routine and the 08:01 trailer check, so we know what the save expects.
2. Work out which service-port commands are safe to use before the main loop dies.
3. Plan a recovery that keeps the CPU in polled code: load the original 08:01 image with `$8C`, then start
   the save without depending on the damaged main loop.
