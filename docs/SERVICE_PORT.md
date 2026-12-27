# Service port (BRDIN* / BRDOUT*) — decoded protocol

The rear-header serial port (pin 3 = IN / BRDIN*, pin 1 = OUT / BRDOUT*, GND = pin 12) is the 68HC11 SCI. It
was used by Tandberg's TDT 4120 "BIRD" tester. Decoded from firmware rev 07:08 (bank 1 $1D71 dispatcher,
$1E47 receive handler, $1E0C argument collector). **It is a debug monitor: peek, poke and call** — which makes
the "RAM-loaded helper" plan (DESIGN.md Mode B2) possible without the BOOT pin and without touching flash.

Status: **working on the drive (2026-12-11)** — unlock answered `00` at 19,200 baud. Client: `tools/svcport.py` (read-only).

## Link

- 68HC11 SCI, 8N1. SCCR2 = $2C (TE, RE, RIE) in normal operation, so the port is live while the drive runs.
- BAUD = $12 → E/192. With E = crystal/4: 19,200 baud for 14.7456 MHz, 18,750 for 14.4 MHz. Confirm by
  measuring a reply's bit width with the logic analyzer (52.1 µs = 19,200; 53.3 µs = 18,750).
- The `*` names and the DM7406 open-collector inverters on the board suggest the lines may be **inverted and/or
  open-collector**: measure before connecting (see "First contact").

## Framing

- After reset `$3422 = $20`: the port is **locked**. The first byte must be `$8E`, which is dispatched as
  command `$8E` (unlock) and needs 8 key bytes. Any other byte gets `$94` (sync expected).
- Unlock: `8E 55 00 AA FF 5F A0 93 6C` → `00`. The port then stays open until `$8F` or reset. A wrong key
  replies `$87` and the port waits for `$8E` again. The same key guards the `$8C` loader.
- Command byte = **group (bits 7–5) × 32 + index (bits 4–0)**; group tables at bank 1 $1F05, entry counts at $1F15.
  Each entry: handler address, number of argument bytes, flags.
- Argument bytes follow the command byte; they are stored reversed, so **16-bit values are sent low byte first**.
- **A command with arguments is acknowledged with `00` right after the command byte** ($1DFB); send the
  arguments after that. Then the command replies: a status byte (`00` OK), data replies are `00` then the
  data byte(s). So a peek is `C1` → `00`, `lo hi` → `00 data`; unlock is `8E` → `00`, key → `00`.

| Status | Meaning |
| --- | --- |
| 00 | OK |
| 81 | unknown / unimplemented command (table entry $5648) |
| 85 | previous deferred command still running |
| 87 | bad argument |
| 82, 92 | not allowed in the drive's current state (flags 10h / 08h) |
| 8A | refused / failed |
| 94 | locked: `$8E` expected |
| 80, 84, 86, 8F | serial overrun / framing / noise. After one of these the firmware **ignores input until a
BREAK** (framing error with data 0, bank 1 $1E4D), answers `84`, and is ready again; `svcport.py` does this
automatically. Seen once right after `mt fsr 100` (overrun, `86`) while the drive was busy |

Flags: 40h = run immediately inside the SCI interrupt; otherwise the command is deferred to the main loop and only
one may be pending. 08h = refused when $200C bit 0 is set; 10h = refused when the drive is busy ($62).

## Command table (implemented entries)

Unimplemented ($5648 → `81`): $00, $01, $02, $05, $07, $21, $22, $23, $29, $64, $67, $68, $69, $6A, $84, $85, $86, $8A, $C2, $C3, $C9, $CC, $E0, $E2, $E3, $E4, $E5, $EF, $F8.

| Cmd | Handler | Arg bytes | Flags | Runs | Identified as |
| --- | --- | --- | --- | --- | --- |
| $03 | $58AC | 1 | 08 | deferred (main loop) |  |
| $04 | $58F5 | 0 | 08 | deferred (main loop) |  |
| $06 | $58E0 | 3 | 08 | deferred (main loop) |  |
| $08 | $591A | 0 | 08 | deferred (main loop) |  |
| $09 | $585E | 4 | 08 | deferred (main loop) |  |
| $0A | $5837 | 0 | 08 | deferred (main loop) |  |
| $0B | $58C8 | 1 | 08 | deferred (main loop) |  |
| $0C | $5852 | 1 | 08 | deferred (main loop) |  |
| $0D | $5885 | 0 | 48 | immediate (in ISR) |  |
| $20 | $5A0B | 0 | 08 | deferred (main loop) |  |
| $24 | $59FF | 0 | 48 | immediate (in ISR) |  |
| $25 | $59ED | 0 | 48 | immediate (in ISR) |  |
| $26 | $5995 | 0 | 08 | deferred (main loop) |  |
| $27 | $5A90 | 1 | 4E | immediate (in ISR) |  |
| $28 | $5978 | 0 | 40 | immediate (in ISR) |  |
| $2A | $5A26 | 1 | 5E | immediate (in ISR) |  |
| $40 | $1F97 | 0 | 18 | deferred (main loop) | wrapper → $578C/$560E (carry clear variant) |
| $41 | $1F39 | 0 | 18 | deferred (main loop) | wrapper → $578C/$560E |
| $42 | $1FA6 | 0 | 18 | deferred (main loop) |  |
| $43 | $1FAD | 0 | 18 | deferred (main loop) |  |
| $44 | $1F9F | 0 | 18 | deferred (main loop) |  |
| $45 | $1F6C | 0 | 08 | deferred (main loop) |  |
| $46 | $1F41 | 0 | 08 | deferred (main loop) |  |
| $60 | $5B91 | 2 | 18 | deferred (main loop) |  |
| $61 | $5B60 | 2 | 18 | deferred (main loop) |  |
| $62 | $5B43 | 0 | 18 | deferred (main loop) |  |
| $63 | $5B35 | 0 | 18 | deferred (main loop) |  |
| $65 | $5B03 | 0 | 18 | deferred (main loop) |  |
| $66 | $5B1B | 1 | 18 | deferred (main loop) |  |
| $80 | $5C2B | 0 | 48 | immediate (in ISR) |  |
| $81 | $5C55 | 0 | 48 | immediate (in ISR) |  |
| $82 | $5CB5 | 0 | 48 | immediate (in ISR) |  |
| $83 | $5C94 | 0 | 48 | immediate (in ISR) |  |
| $87 | $5C7D | 0 | 48 | immediate (in ISR) |  |
| $88 | $5C66 | 0 | 48 | immediate (in ISR) |  |
| $89 | $5D4E | 1 | 18 | deferred (main loop) |  |
| $8B | $5CD6 | 4 | 48 | immediate (in ISR) |  |
| $8C | $5BF7 | 0 | 4C | immediate (in ISR) | **DANGER** — switches to BAUD $01 and enters a keyed polled loader at $1841/$192B (probably firmware download). Never send. |
| $8D | $5D0C | 0 | 18 | deferred (main loop) |  |
| $8E | $5D87 | 8 | 40 | immediate (in ISR) | **unlock**: 8-byte key `55 00 AA FF 5F A0 93 6C` (also the sync byte after reset) |
| $8F | $5D42 | 0 | 40 | immediate (in ISR) | **lock** (sync required again) |
| $90 | $5C24 | 0 | 48 | immediate (in ISR) |  |
| $91 | $5C1D | 0 | 48 | immediate (in ISR) |  |
| $A0 | $6117 | 2 | 08 | deferred (main loop) |  |
| $A1 | $6195 | 1 | 08 | deferred (main loop) |  |
| $A2 | $6254 | 0 | 08 | deferred (main loop) |  |
| $A3 | $6131 | 3 | 08 | deferred (main loop) |  |
| $A4 | $61AA | 0 | 08 | deferred (main loop) |  |
| $A5 | $620B | 0 | 08 | deferred (main loop) |  |
| $A6 | $614E | 1 | 08 | deferred (main loop) |  |
| $A7 | $61CC | 0 | 08 | deferred (main loop) |  |
| $A8 | $622D | 0 | 08 | deferred (main loop) |  |
| $A9 | $5ED8 | 0 | 18 | deferred (main loop) |  |
| $AA | $6025 | 1 | 48 | immediate (in ISR) |  |
| $AB | $5E0B | 1 | 48 | immediate (in ISR) |  |
| $AC | $61E4 | 0 | 08 | deferred (main loop) |  |
| $C0 | $652C | 3 | 40 | immediate (in ISR) | **poke**: lo, hi, data → writes one byte (no bank select) |
| $C1 | $6416 | 2 | 40 | immediate (in ISR) | **peek** (current bank): lo, hi → `00`, byte |
| $C4 | $6516 | 3 | 40 | immediate (in ISR) | EEPROM byte write (lo, hi, data; waits for programming) — **writes EEPROM** |
| $C5 | $64DF | 0 | 40 | immediate (in ISR) |  |
| $C6 | $6326 | 1 | 40 | immediate (in ISR) |  |
| $C7 | $6304 | 0 | 48 | immediate (in ISR) |  |
| $C8 | $6472 | 4 | 40 | immediate (in ISR) |  |
| $CA | $630B | 2 | 00 | deferred (main loop) | **call**: lo, hi → JSR address in current bank, then `00` |
| $CB | $64A4 | 0 | 40 | immediate (in ISR) |  |
| $CD | $6501 | 4 | 40 | immediate (in ISR) |  |
| $CE | $633E | 3 | 40 | immediate (in ISR) |  |
| $CF | $6353 | 6 | 40 | immediate (in ISR) |  |
| $D0 | $62BF | 10 | 00 | deferred (main loop) | call with registers (10 bytes: target, X, Y, A, B, CCR …), returns registers |
| $D1 | $64EF | 0 | 40 | immediate (in ISR) |  |
| $D2 | $64C7 | 1 | 40 | immediate (in ISR) |  |
| $D3 | $653C | 2 | 40 | immediate (in ISR) | writes $0400/$0401 (lo, hi) with interrupts off — unknown device |
| $D4 | $63F8 | 3 | 40 | immediate (in ISR) | **peek** with bank: lo, hi, bank(0/1) → `00`, byte |
| $D5 | $642F | 6 | 40 | immediate (in ISR) |  |
| $D6 | $4886 | 3 | 00 | deferred (main loop) | **call with bank**: lo, hi, bank → switches PD5, JSR, restores |
| $D7 | $48CB | 11 | 00 | deferred (main loop) | call with bank + registers (11 bytes) |
| $D8 | $638E | 4 | 00 | deferred (main loop) | EEPROM range operation ($0E00 + offset, length ≤ 512) |
| $E1 | $65F8 | 0 | 48 | immediate (in ISR) |  |
| $E6 | $66C2 | 0 | 40 | immediate (in ISR) |  |
| $E7 | $6638 | 0 | 40 | immediate (in ISR) |  |
| $E8 | $6655 | 0 | 40 | immediate (in ISR) |  |
| $E9 | $66AA | 0 | 40 | immediate (in ISR) |  |
| $EA | $66E1 | 0 | 40 | immediate (in ISR) |  |
| $EB | $6749 | 1 | 48 | immediate (in ISR) |  |
| $EC | $6768 | 1 | 40 | immediate (in ISR) |  |
| $ED | $6737 | 1 | 40 | immediate (in ISR) |  |
| $EE | $65B7 | 1 | 40 | immediate (in ISR) |  |
| $F0 | $65DB | 1 | 40 | immediate (in ISR) |  |
| $F1 | $6667 | 1 | 40 | immediate (in ISR) |  |
| $F2 | $66F5 | 0 | 40 | immediate (in ISR) |  |
| $F3 | $6604 | 0 | 48 | immediate (in ISR) |  |
| $F4 | $6629 | 0 | 40 | immediate (in ISR) |  |
| $F5 | $6701 | 2 | 40 | immediate (in ISR) |  |
| $F6 | $6683 | 0 | 48 | immediate (in ISR) |  |
| $F7 | $65C9 | 0 | 48 | immediate (in ISR) |  |

Groups 6–7 (immediate) are the monitor. First pass over groups 0–5 (static analysis, 2026-12-11; a call-graph
scan of which I/O each handler can reach):

| Group | What the handlers do | Evidence |
| --- | --- | --- |
| 0 ($03, $04, $06, $08, $0B) | reach the drive-control ASIC ($0800–$081B) and the buffer/DMA block ($0600, $0809) | prime candidates for motion / head / read-channel functions |
| 1 ($20, $24–$2A) | post a task number to the main loop through bank 1 $4D34 (e.g. $20 → task 6, $27 → task 8); $27/$2A take a 1-byte argument | looks like the tester's "run function N" entry |
| 2 ($40–$46) | thin wrappers into bank 1 $578C / $709A / $704F / $70D2 / $937A / $93E0 | not yet identified |
| 3 ($62, $63) | touch $0601/$0602/$0607 | buffer / formatter status |
| 4 ($8B, $8D) | reach the ASIC $0800–$081B and $0600–$0609 | test sequences; `$8C` = keyed loader (never send) |
| 5 ($A0–$AC) | read/write an 84-entry parameter table at $391F (`$A0`: value, index) | drive parameters (likely the EEPROM-backed set) |

Other I/O seen: $0400/$0401 is the SCSI controller (index register / data); `$D2`/`$D3` read/write it.

Next: name the bank 0 task table behind $4D34 and the ASIC registers, using RAM snapshots taken through the port
before and after ordinary SCSI operations (rewind, load, space, read) to see which variables track motion,
direction and track number.

## Measurements

- 2026-12-11, drive powered, nothing connected: **pin 1 (OUT) = 0 V, pin 3 (IN) = 0 V** at idle. A normal
  TTL serial line idles high, so both lines are most likely **inverted** (RS-232 polarity at TTL levels), and
  pin 1 is probably the open-collector output of a DM7406 inverter (needs a pull-up).
- Same day, 4.7 kΩ pull-up from pin 1 to +5 V: **pin 1 = 0.114 V** at idle (≈1 mA sunk, a saturated transistor).
  → **pin 1 is an inverted, open-collector output**: idle (mark) = low, data bits pull up through the resistor.
  Keep the pull-up permanently and invert the line before the adapter's RX. Pin 3 idling at 0 V suggests the
  input is inverted too (adapter TX must idle low).
- **First contact, 2026-12-11: unlock replied `00` at 19,200 baud** → E = 3.6864 MHz, MCU crystal 14.7456 MHz;
  both lines inverted (confirmed).
- `svcport.py verify`: flash bytes read through the port in both banks (reset vectors, dispatcher tables,
  unlock key, reset code) **match the firmware image**; `peek 0E47 10` returns the EEPROM serial `SN41413055`.

### Working connection: a USB-RS232 adapter

Wiring diagrams: [USB-RS232](service-port-usb-rs232.svg) · [genuine FTDI USB-TTL cable](service-port-dtech-ttl.svg)
(generated by `tools/make_adapter_svgs.py`).

Adapter used: **Gearmo GM-FTDI-LED** (USB to RS-232, DB9 male, FTDI FT232R, serial `B001S94W`, LED per signal).
Its FT232R must keep normal polarity: never run `tools/ft232r_invert.py` on it.

RS-232 is already inverted relative to TTL and its receivers switch at ~1 V, so a plain USB-RS232 adapter
talks to the drive directly, with a pull-up on the drive's output and a clamp on its input:

| DB9 | Signal | Connection |
| --- | --- | --- |
| 2 | RXD | drive pin 1 (OUT), plus 4.7 kΩ pull-up from pin 1 to +5 V |
| 3 | TXD | 4.7 kΩ in series → drive pin 3 (IN); at pin 3, 1N914/1N4148 to GND (stripe at pin 3) and to +5 V (stripe at +5 V) |
| 5 | GND | drive pin 12 |

+5 V from the drive's power connector or any USB 5 V source with grounds tied. The clamp keeps the adapter's
±6–12 V swing at −0.6…+5.6 V on pin 3. (Inverting via the FT232R EEPROM failed: the three FT232R adapters tried
were clones, serial `A50285BI`, that ignore EEPROM writes.)

## First contact (read-only)

1. Drive powered, **no cartridge**, host idle. Nothing on pins 2 or 6.
2. With a meter (or the analyzer), check the idle level of pin 1 (OUT) and pin 3 (IN) against pin 12:
   - pin 1 ≈ 5 V idle → normal TTL polarity. Pin 1 ≈ 0 V → add a 4.7 kΩ pull-up to 5 V; if it is still low at
     idle, the line is inverted (use an inverter such as a 74HC04, or an FTDI adapter set to invert RX/TX).
   - pin 3: note the idle level; the adapter's TX must idle at the same level the drive expects (high for a
     normal line, low for an inverted one).
3. Wire: adapter GND → pin 12, adapter RX ← pin 1, adapter TX → **1 kΩ series resistor** → pin 3.
   Optional: analyzer D0 on pin 1 and D1 on pin 3 to see both directions.
4. `python3 tools/svcport.py /dev/ttyUSB0 unlock -v` → expect `00`. If nothing: try `--baud 18750`, then
   check polarity.
5. `python3 tools/svcport.py /dev/ttyUSB0 verify` → flash bytes read through the port must match the image.

EEPROM writes (`$C4`) and the calls `$CA`/`$D6`/`$D0` are deliberately not in the client. The `$C0` poke is used
only by `speed fix` (one byte, `$2880`). `$D7` is used only by the `head` commands, and only to call the firmware's
own head routines `$7A59` and `$7ACF` (see [Head positioning](#head-positioning-and-offset-2026-12-14)).
`$8C` must never be sent.

## RAM variables (from snapshots through the port)

Internal RAM after SCSI steps (data/ram/2026-12-11_scsi_steps):

| Address | No tape | BOT | after `fsr 100` | after read | after rewind | Reading |
| --- | --- | --- | --- | --- | --- | --- |
| $0067, $00D3 | 00 | 22 | 20 | 20 | 22 | bit 1 = **at BOT** |
| $0065 | 00 | 00 | 0A | 0A | 00 | positioned away from BOT (state code) |
| $0074 | FF | FF | 08 | 09 | 09 | counts commands that moved/read |
| $0064, $0068, $007E, $0072, $007C | 00 | 00 | set | set | set | set once the tape has moved |
| $00EA–$00EE, $00F0–$00F5 | FF/00 | FF/00 | set | same | same | captured once after the first motion |
| $00C8–$00CB, $00D0–$00D1, $00DF–$00E6 | — | — | — | — | — | rising counters (timers / time stamps) |

The block position and track number are not in internal RAM; next: external RAM ($2000–$3FFF) across a move
to a later track.

External RAM ($2000–$3FFF) at BOT, block 100, block 1100, after rewind
(data/ram/2026-12-11_scsi_steps_external, 1,152 bytes vary):

| Address | BOT | blk 100 | blk 1100 | rewind | Reading |
| --- | --- | --- | --- | --- | --- |
| $20E3 (16-bit) | 0000 | 0064 | 044C | 0000 | **host logical block position** (100, 1100; reset by rewind) |
| $20B3, $2B6B | (prev) | 0064 | 044C | 044C | last positioned block (not cleared by rewind) |
| $2B49 | — | 00C9 | 04B1 | 04B1 | position + 101: read-ahead limit? |
| $3563 (32-bit), $3578 | FFFFFF88 | 000003F2 | 00000E6D | FFFFFF88 | **signed physical tape position** (−120 at BOT, 1010, 3693; ≈2.7 counts per block) |
| $3002–$3346, 4-byte slots | — | blocks 100–309 | blocks 1100–1309 | — | **read-ahead buffer directory**: ~210 block numbers held in the buffer |
| $206A, $2112, $2769 | 3000 | 3188 | 30C0 | 3000 | buffer directory pointers |
| $37BB–$389F | — | — | — | — | rolling log: 7-byte records, 16-bit time + code ($21, $23, $2F/$30/$32 …) — motion/event trace |
| $2B24 | 01 | 01 | 02 | 03 | counts positioning operations |

Takeaways: after a space the drive reads ahead about 210 blocks into its buffer (that is why a following
`dd` returned instantly); a physical tape-position counter exists at $3563; the motion log at $37BB will show
what each SCSI command does on tape. The track number is not identified yet — all data on this tape is on
track 0.

## Tape-motion layer (static analysis, 2026-12-11)

| Item | Where | What it is |
| --- | --- | --- |
| `$28A0` | RAM, shadow of PORTA (`$00`) | motor/drive control lines; every change is logged. **PA6 (bit 6) = direction**: 1 forward (position counts up), 0 reverse. PA3/PA4/PA5 other control lines |
| `$9359/$939E/$93BF/$9404/$937A/$93E0/$938C/$93F2` | bank 1 | clear/set PA3, PA4, PA6, PA5 (with log codes 1–4) |
| `$9457` | bank 1 | event logger → 7-byte records at `$37BB…` (code, caller, `$3404`, TCNT, `$28A0`); pointer `$389C` |
| TIC1 interrupt → `$6F2A` | bank 1 | tachometer edge: physical position `$3563` ± 1 by PA6 |
| `$7444` | bank 1 | start the capstan with speed index `$2880` (ramp tables at `$6BE1–$6D26`) |
| `$757C`, `$709A` | bank 1 | stop; stop and wait until stopped |
| `$71FD` / `$71B6` | bank 1 | start **forward** / **reverse** with BOT/EOT zone checks (`$2016`) |
| `$7ACF` (A = track) | bank 1 | **seek the head to track A** (table + offsets → stepper target via `$7830`), sets `$0066`; see [Head positioning](#head-positioning-and-offset-2026-12-14) |
| `$0066` | RAM | **current track** |
| `$3713` | RAM | last track index (14 on this QIC-120 cartridge = 15 tracks; 17 = QIC-150) |
| `$205E` | RAM | the format's read/write speed index (5 here); `$2880` = speed used for the next start |
| `$2016` | RAM | tape zone (3 at BOT, 6 mid-tape; 8/9 near EOT block forward motion) |

Service commands in group 2 are motion commands:

| Cmd | Does | Notes |
| --- | --- | --- |
| `$40` | start **forward** (via `$71FD`), wait until at speed | deferred; refused if the drive is busy |
| `$41` | start **reverse** (via `$71B6`), wait until at speed | |
| `$42` | **stop** and wait until stopped | |
| `$43` / `$44` | forward / reverse at the format speed `$205E`, then `$43` steps the head through tracks 0…`$3713` (`$7C95` → `$7ACF`) | a head-stepping test |
| `$45` / `$46` | set / clear PA6 and start (`$70B2`) without zone checks | avoid |

None of these enables write current. Whether the read channel (RPLSTST) is active while the tape is moved this
way is the next thing to test on the drive.

### First service-controlled motion (2026-12-11)

`scripts/service_motion_capture.sh`, write-protected scratch cartridge at BOT: `$40` (forward) replied `00`
and the tape moved. **RPLSTST (pin 5) carried flux immediately, with no SCSI read active**; bit cell 824 ns
(nominal 833), pin 10 and pin 8 active as during reads. The analyzer stopped 0.5 s after the tape started, so
the script stopped the tape; the 0.5 s captured is the lead-in before block 1 (mixed intervals, then a clean
1-cell preamble) — no block yet. Next: a longer capture.

### First non-SCSI read pass (2026-12-11) — working

At 24 MHz the FX2 analyzer kept quitting ~0.5 s after the motor started; at **16 MHz** it ran through.
`scripts/service_motion_capture.sh` (motion runner started before the analyzer, default 16 MHz), scratch
QIC-120 cartridge from BOT, 8 s forward via service command `$40`, stopped by `$42`:

- bit cell 834.2 ns (nominal 833.3, speed 99.9 %); first block 1.57 s after capture start
- **1,643 blocks (addresses 1–1643) decoded in one continuous pass, no SCSI command, no retries, no stops**
- 1,641 CRC-good and **byte-identical to `test2m.bin`**; blocks 230–231 CRC-bad in this pass (~100 GCR errors
  each; they read clean in the SCSI whole-tape capture) — exactly what a second pass and the multi-pass
  merge are for
- capture `data/captures/2026-12-11_service_forward_8s_16MHz.bin.xz`, outputs `data/decoded/service_forward_8s.*`

This is the core of the no-retry reader: the drive's own motion commands stream the tape past the head and
pin 5 carries every block. Still to add: head seek to other tracks (`$7ACF`), reverse passes, and running a
whole track end to end.

### Speed index matters (2026-12-11)

After a PC reboot (and likely a drive power cycle) the same `$40` forward ran the tape much faster: pin 5 at
~2.4 M pulses/s instead of ~0.77 M, RCLK unlocked, no decodable blocks. `$40` starts the motor with the speed
index in `$2880`; the good pass had `$2880` = `$205E` = 5 (this cartridge's read speed) left over from SCSI reads.
`svcport.py speed` shows both; `speed fix --yes` copies `$205E` into `$2880` with the `$C0` poke — the first
RAM write through the port, limited to that one byte.

**Read channel too.** With `$2880` fixed to 5 the tape ran at the right speed, but RCLK locked at ~4 MHz
(a clean square wave, vs ~1.2 MHz in the good pass) and RPLSTST pulses had the wrong widths: after a power-up
the read channel is set for another format. A SCSI read sets both speed and channel for the cartridge, so
`service_motion_capture.sh` now reads one block over SCSI and rewinds before each service pass, and refuses to
move the tape if `$2880` ≠ `$205E`.

### Damaged spot at blocks 230–231 (brake-band damage)

Both service passes lost the same ~10 bytes in block 230 (around byte 330) and block 231 (around byte 190),
about a third of an inch apart, ~8.5 ft past block 1 on track 0 (roughly 18–19 ft from BOT by the position
counter). The blocks had read cleanly over SCSI the night before. A SCSI read with default retries
(24) afterwards read blocks 1–220, then retried the record containing 230–231 for ~70 s and failed
(position lost). Decoding the drive's retry passes together with both service passes recovered block 230
(tracking-PLL retry on one retry pass); block 231 had no CRC-consistent candidate in 6 readings.

Cause (owner): damage from removing degraded, sticky brake bands that had adhered to the tape surface
during decades of storage. Most cartridges in the collection have such a spot where the band rested, near
the start of the tape and across the full tape width, so every track crosses it. The spot is getting worse
with passes; keep passes over it to a minimum (RETRIES=1, clean the head) and capture every pass.

### Choosing a permanent adapter

A genuine FTDI USB-TTL adapter with both lines inverted in its EEPROM replaces the RS-232 adapter and diode
clamp; pin 1 still needs a 4.7 kΩ pull-up to +5 V (open-collector output) and a 1 kΩ series resistor on TX is
cheap protection. Prefer 5 V signal levels (FTDI TTL-232R-5V, SparkFun DEV-09718, Adafruit FTDI Friend set to
5 V); 3.3 V FTDI parts (TTL-232R-RPi, UMFT234XF) should also work into the drive's TTL input. CH340, CP2102 and
PL2303 adapters cannot invert.

Results so far: three FT232R adapters with the clone serial `A50285BI` ignored the invert write; a **DTECH
FT232RL** USB-TTL cable (serial `ABBL9PZO`, 2026-12-27) passed: `invert TXD=on RXD=on` after the write and an
unplug/replug.

Acceptance test for any FT232R adapter (clones are common; step-by-step version with the expected output:
[BUILDING_AN_INTERFACE.md](BUILDING_AN_INTERFACE.md#how-to-tell-whether-an-ft232r-adapter-can-be-programmed)):
1. `udevadm info -q property -n /dev/ttyUSB0 | grep ID_SERIAL_SHORT` — `A50285BI` is the common clone serial.
2. `sudo ~/venvs/tdc/bin/python tools/ft232r_invert.py --apply`, replug, run again without `--apply`: it must
   report `invert TXD=on RXD=on`. Clones accept the write silently and keep the old value.

## Head positioning and offset (2026-12-14)

### The `$D7` register call

`$D7` (handler `$48CB`) runs a subroutine in either bank with registers set. It takes 11 argument bytes and is
deferred to the main loop, like the motion commands. The argument collector (bank 1 `$1E0C`) stores byte *i* at
`$282C + (N − 1 − i)`, so in send order:

| Byte | Stored at | Meaning |
| --- | --- | --- |
| 0, 1 | `$2836`, `$2835` | target address, low then high |
| 2 | `$2834` | bank (0/1) |
| 3, 4 | `$2833`, `$2832` | Y, low then high |
| 5, 6 | `$2831`, `$2830` | X, low then high |
| 7 | `$282F` | A |
| 8 | `$282E` | B |
| 9 | `$282D` | CCR bits to set |
| 10 | `$282C` | CCR bits to clear |

The reply is `00` (argument ack), then 8 register bytes and 1 more byte. `svcport.Port.call()` wraps it.

### Head routines (bank 1)

| Routine | Input | What it does |
| --- | --- | --- |
| `$7A59` | A = signed offset in units | `$3711` = A × `$3714` (sixteenths of a step). Does not move the head |
| `$7ACF` | A = track | D = table[`$3719` + 2·track] + `$3711`; − `$3715` if `$7E` bit 1 (write-head offset); `$7CDD` adjustment if `$64` bit 0 and not `$7E` bit 0; D >>= 4 with rounding; `$7830` moves the stepper there (target `$36FF`, wait while `$7D` bit 3); `$0066` = track |

| RAM | Meaning |
| --- | --- |
| `$2009` | stepper position now (steps) |
| `$36FF` | stepper target |
| `$3711` | head offset, signed, sixteenths of a step |
| `$3713` | last track index |
| `$3714` | one offset unit, sixteenths of a step (per format) |
| `$3719` | track-centre table, 16-bit, sixteenths of a step |

Callers of `$7A59` show how the firmware itself uses offsets:
- `$A794`, the read-retry path, steps through the table at `$A7E2` = 0, 0, −4, −4, +4, +4.
- When `$64` bit 0 is set it uses `$A7CE` instead: 0, 0, −4, +4, −2, +2, −6, +6, −8, +8, −3, +3, −1, +1, −5, +5,
  −7, +7, −9, +9.
- `$AAB8` uses −15; `$AB0C` and `$9F56` reset it to 0. `$3711` is also cleared at `$7D1B`, `$88DB`, `$9246`/`$9251`.

### Values on this drive with the QIC-120 scratch cartridge

After a SCSI prime read, `$3713` = 14 (15 tracks) and `$3714` = 38, so **one unit = 2.375 steps**. Flags `$64`,
`$68` and `$7E` were all `04`; bit 2 is not tested in the seek path. Before the cartridge is identified the drive
holds QIC-525 defaults (`$3713` = 25, `$3714` = 36).

Track centres (steps): 0:1733 1:1689 2:2058 3:2014 4:1652 5:1607 6:1977 7:1933 8:1814 9:1770 10:1896 11:1851
12:2139 13:2095 14:1570. Neighbouring tracks are 37–45 steps apart (about 40 on average); each odd track sits
44 steps from its even partner.

### Tests on the drive

`svcport.py head offset N --yes` calls `$7A59` with N, then `$7ACF` with the current track, and checks the
stepper against the expected position. With the tape stopped, every move matched: +4 → 1743, −4 → 1724, 0 →
1733, ±6 → ±14 steps, ±8 → ±19, ±9 → ±21.

**The offset survives motion.** The motor start (`$40`) does not re-seek: `head status` after each 8 s pass showed
the stepper still at the offset position. `service_motion_capture.sh` takes `HEAD_OFFSET=N` (and `HEAD_WIDE=1`
for ±9), sets it after the rewind, refuses to move the tape unless the head reports OK, and puts it back to 0
at the end. `scripts/offset_sweep.sh` runs a series of these passes with rests; `tools/offset_quality.py`
decodes and scores them. Results are in [READ_STRATEGY.md](READ_STRATEGY.md#head-offset-sweeps-2026-12-14).

Not yet tested: `$7ACF` with other tracks, and stepping the head while the tape is moving.


### Position counter during motion (2026-12-14, `tools/counter_watch.py`)

- `$3563` counts continuously while the tape moves: about 140 counts per 0.24 s (≈ 590 counts/s at read speed
  index 5), up going forward, down going in reverse. It reads −120 at BOT after the prime; after a reverse run into
  BOT it read −118.
- Service-port peeks answer in about 16 ms during motion (4 bytes ≈ 16 ms; 5 status bytes ≈ 20 ms).
- **Torn reads:** the four bytes are read one at a time, so a carry between them can give a wrong value
  (2678 → 2561 → 2958). The app reads twice and takes a third read when the two disagree.
- **The port goes quiet at BOT:** when a reverse run reached BOT and the drive stopped by itself, one peek took
  30.5 s (the serial code's break-and-retry got it through). The drive was busy with its BOT handling; the tape
  had already stopped.
- The motor-start command (`$40`/`$41`) answers after ~325 ms. `$007D` reads `12` going forward and `02` in reverse
  (bit 4 = direction); `$2016` (zone) went 05 → 06 about 1 s after leaving BOT and read 03 at BOT. Neither showed a
  "moving / stopped" flag, so the app takes "counter unchanged for 1 s" as the drive having stopped.
