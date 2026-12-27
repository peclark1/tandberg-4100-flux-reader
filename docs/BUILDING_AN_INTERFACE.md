# Building your own interface to the TDC 4100

Everything needed to read a QIC cartridge on a Tandberg TDC 4100 **without the drive's own read retries**:
the drive moves the tape under service-port control, a USB logic analyzer records the raw read pulses, and
software decodes them. This page is the implementer's summary; the linked documents have the evidence and
history. The reference implementation is [`qicrecover/real.py`](../qicrecover/real.py) (about 450 lines,
tested on the drive) together with [`tools/svcport.py`](../tools/svcport.py) (the service-port client) and the
decoder package [`qicflux/`](../qicflux).

Status (2026-12-16): proven end to end on one drive (firmware rev 07:08) with QIC-120 cartridges: whole-track
forward and reverse passes, head seek and head offset, position counter, decode to byte-identical data.
QIC-150 decoded from SCSI-driven reads; QIC-525 on synthetic flux only.

## Safety rules (learned the hard way)

- **Write-protect source cartridges (SAFE).** Nothing below enables write current, but a stray SCSI command could.
- **Never send service command `$8C`** (keyed firmware loader). Never use `$C4` (EEPROM write).
- **Never ground TEST (header pin 2) or pin 6 at power-up.** Never run self-test 2 or the TEST-jumper
  erase/write codes with a cartridge you care about.
- Do not flash firmware. `data/firmware/TDC4200-labelled_0801_CORRUPT_do-not-flash.bin` is corrupt.
- **Never move the tape without a running capture**, and stop the tape on every exit path (errors, Ctrl-C,
  a dead capture). Every pass over a damaged tape costs it something.
- For SCSI reads of damaged tapes, cut the drive's retries (`scripts/set_read_retries.sh 1`); the default (24)
  shuttles the tape over the bad spot for over a minute.

## Hardware

| Part | Connection | Notes |
| --- | --- | --- |
| FX2LP logic analyzer ("Saleae Logic" clone, USB 0925:3881, sigrok `fx2lafw`) | D0 → rear-header **pin 5** (RPLSTST, raw read pulses), GND → **pin 12** | Optional D1–D4 → pins 6/7/8/10 for debugging. Pin 7 = RCLK. Check the hookup: `tools/analyzer_check.py` |
| Service port | header **pin 1** = drive OUT, **pin 3** = drive IN, **pin 12** = GND | 68HC11 SCI, **19,200 baud 8N1, both lines inverted**; pin 1 is **open-collector**: 4.7 kΩ pull-up to +5 V |
| Service-port adapter | a USB-RS232 adapter (used here: Gearmo GM-FTDI-LED) with a pull-up and a diode clamp, **or** a genuine FTDI USB-TTL cable set to inverted (DTECH FT232RL) - **not** a cheap FT232R clone | see [the next section](#the-service-port-adapter) |
| SCSI host adapter | to the drive's SCSI port | used only for the one-block "prime" read and rewinds (`mt`, `dd`, or sg3-utils) |

Pinout diagram: [header-pinout.svg](header-pinout.svg); photos in [photos/](photos/).

## The service-port adapter

The drive's service port is **inverted** (idle = low, RS-232 polarity at TTL levels) and its output (pin 1)
is **open-collector**. Measured on the drive: both lines at 0 V when idle; with a 4.7 kΩ pull-up, pin 1 idles
at 0.11 V. So an ordinary USB-TTL serial adapter (idle high) does not talk to it as it is.

### Cheap FTDI adapters do not work

The usual fix for inverted lines is an FTDI FT232R adapter with TXD and RXD inverted in its EEPROM
(`tools/ft232r_invert.py --apply`). **All three FT232R adapters tried were clones** (USB serial number
`A50285BI`, the common clone serial): they **accept the EEPROM write without an error and keep the old
setting**, so the lines stay non-inverted. Adapters based on CH340, CP2102 or PL2303 cannot invert at all.

### A genuine FTDI USB-TTL cable (DTECH FT232RL)

Once an FT232R cable has passed the test below and is set to inverted, it connects with just two resistors:

![DTECH FT232RL USB-TTL cable to the service port](service-port-dtech-ttl.svg)

| DTECH socket pin | Signal | Colour | Connect to |
| --- | --- | --- | --- |
| 5 | RXD | yellow | drive header **pin 1**, plus a **4.7 kΩ** pull-up from pin 1 to the cable's **VCC** |
| 4 | TXD | orange | **1 kΩ** in series, then drive header **pin 3** |
| 1 | GND | black | drive header **pin 12** |
| 3 | VCC (+5 V on the DTECH) | red | the pull-up only |
| 2, 6 | CTS, RTS | brown, green | not connected |

The DTECH FT232RL cable is the 5.0 V TTL version; its socket follows FTDI's standard colours (pinout
confirmed from the DTECH listing). Other cables: check the colours against the label. Diagram source: `tools/make_adapter_svgs.py`.

If you do want a USB-TTL adapter, it must be a **genuine** FTDI part (e.g. FTDI TTL-232R-5V, SparkFun
DEV-09718, Adafruit FTDI Friend at 5 V). **Confirmed working (2026-12-27): a DTECH FT232RL USB-TTL cable**
(serial `ABBL9PZO`) kept TXD and RXD inverted after an unplug and replug, and unlocked the drive (`00`) wired
as in the diagram below. Pin 1 still needs the 4.7 kΩ pull-up to +5 V, and a 1 kΩ resistor
in series with TX is cheap protection.

### How to tell whether an FT232R adapter can be programmed

Genuine and clone FT232R chips look the same to the computer: both show up as `0403:6001 Future Technology
Devices International ... FT232 Serial (UART) IC` in `lsusb`, and both use the same driver. The only
reliable test is to write the invert setting and see whether it stays. Plug in **one** FT232R adapter at a
time: the tool refuses to write when it sees more than one, unless you name the adapter with `--serial`.

1. **Look at the serial number** (a quick hint, not proof):

   ```bash
   ls /dev/serial/by-id/          # usb-FTDI_FT232R_USB_UART_<SERIAL>-if00-port0
   udevadm info -q property -n /dev/ttyUSB0 | grep ID_SERIAL_SHORT
   ```

   `A50285BI` is the serial number shared by many clones, including all three that failed here: treat that
   adapter as a clone. Any other serial still has to pass the next steps.

2. **Read the current setting** (needs `pyusb`: `pip install pyusb` in the Python you use; run it with sudo
   so it can open the USB device):

   ```bash
   sudo ~/venvs/qicrecover/bin/python tools/ft232r_invert.py
   ```

   It prints `invert TXD=off RXD=off (now)` for a normal adapter and ends with `dry run - add --apply to
   write`. If it says `current EEPROM checksum does not match - refusing to write`, the settings memory is
   not in the format a genuine FT232R uses: do not use that adapter.

3. **Write the invert setting**:

   ```bash
   sudo ~/venvs/qicrecover/bin/python tools/ft232r_invert.py --apply
   ```

   Clones accept this without an error, so a successful write proves nothing yet.

4. **Unplug the adapter, plug it back in, and read the setting again** (step 2's command):

   | Result | Meaning |
   | --- | --- |
   | `invert TXD=on RXD=on (now)` | **genuine, programmable**: the setting was kept |
   | `invert TXD=off RXD=off (now)` | **clone**: it ignored the write - use the USB-RS232 adapter instead |

5. **Confirm with a meter** (independent of any software): with the adapter plugged in and nothing
   connected, measure its TX pin against its GND. A normal adapter idles **high** (about 5 V or 3.3 V); an
   inverted one idles **low** (about 0 V), which is what the drive expects.

To put an adapter back to normal: `sudo ~/venvs/qicrecover/bin/python tools/ft232r_invert.py --off --apply`,
then unplug and replug.

### What works: a plain USB-RS232 adapter

The adapter used here is a **Gearmo GM-FTDI-LED**: USB to RS-232, DB9 male, FTDI FT232R chip (it shows up as
`usb-FTDI_FT232R_USB_UART_B001S94W`), with an LED per signal, which makes the TXD/RXD traffic visible while
debugging. Any USB-RS232 adapter should work the same way. **Never run `tools/ft232r_invert.py` on an
FTDI-based RS-232 adapter like this one**: its FT232R drives RS-232 line drivers and must keep normal
polarity. (The tool refuses when more than one FT232R is plugged in; name the TTL cable with `--serial`.)

RS-232 signals are already inverted relative to TTL, and RS-232 receivers switch at about +1 V, so any
ordinary USB-to-RS232 (DB9) adapter talks to the drive directly. It needs a pull-up on the drive's output
and a clamp to keep the adapter's ±6-12 V swing off the drive's 5 V input:

| Adapter DB9 pin | Signal | Connect to |
| --- | --- | --- |
| 2 | RXD (data in) | drive header **pin 1** (drive OUT), plus a **4.7 kΩ** resistor from pin 1 to **+5 V** |
| 3 | TXD (data out) | **4.7 kΩ** in series, then drive header **pin 3** (drive IN). At pin 3: a **1N4148** (or 1N914) diode from pin 3 to GND, stripe towards pin 3, and another from pin 3 to +5 V, stripe towards +5 V |
| 5 | GND | drive header **pin 12** |

![USB-RS232 adapter to the service port](service-port-usb-rs232.svg)

+5 V can come from the drive's power connector or any USB 5 V source, with the grounds tied together. The
clamp keeps pin 3 between about −0.6 and +5.6 V. This is the connection that first worked (2026-12-11), after the FTDI clones failed.

Then, with the drive powered and the port connected (no cartridge needed):

```bash
python3 tools/svcport.py /dev/ttyUSB0 unlock -v     # expect 00 (19,200 baud)
python3 tools/svcport.py /dev/ttyUSB0 verify        # flash bytes read through the port must match the image
```

No reply at all usually means polarity or the missing pull-up. A reply of `94` means the port is up but
locked (send the unlock first). Full measurements and first-contact procedure:
[SERVICE_PORT.md](SERVICE_PORT.md#measurements).

## Analyzer wiring and hookup check

As wired on this drive since 2026-12-10 (Dupont leads on the rear service header; odd pins are the top row):

| Analyzer | Wire | Header pin | Signal | Idle (cartridge in, tape stopped) |
| --- | --- | --- | --- | --- |
| D0 | yellow | 5 | **RPLSTST: flux pulses** (the one the decoder needs) | low |
| D1 | green | 6 | unknown, likely BOOT input: **never ground it** | high |
| D2 | blue | 7 | RCLK, the drive's read clock | free-running ~935 kHz; locks to ~1.15–1.2 MHz on data |
| D3 | purple | 8 | pulse bursts during reads, unidentified | low |
| D4 | white | 10 | high while good blocks pass (block-valid) | high |
| GND | | 12 | ground (even pins 12–20 are all ground) | |

After connecting it (drive powered, cartridge in, tape stopped):

```bash
python3 tools/analyzer_check.py      # 1 s capture; every channel should say OK
```

Right after the drive is switched on, RCLK can run at about 4.4 MHz and pin 5 carry noise while the drive is
still starting up (2026-12-27; normal two minutes later). Wait a minute and check again.
If the drive was switched on after the PC, Linux has no `/dev/nst0` until the SCSI bus is rescanned:
`echo "- - -" | sudo tee /sys/class/scsi_host/host*/scan`.

Then the real proof, a captured 8 s pass and its decode:

```bash
scripts/service_motion_capture.sh ~/snap/check.bin 8 forward
python3 -m qicflux run ~/snap/check.bin --samplerate 16e6 --channel 0 --edges rising --format qic120 \
        -o ~/snap/check.tap --report ~/snap/check.blocks.jsonl
```

On track 0 of the QIC-120 scratch tape this gives about 1,690 blocks.

## Grounding the analyzer

The analyzer's ground clip joins the drive's ground to the PC's through the USB shield. On
2026-12-14 the analyzer stopped by itself (sigrok-cli exit 0, `SR_DF_END`, no USB error) in about 3 of 15
long passes, **only ever while the tape was moving**, and never in 12 minutes of capture with the tape still.
Power the drive and PC from the same strip, add a chassis-to-chassis ground wire, keep probe leads short and
grounded right at the header. Put the analyzer on its own rear USB port, not sharing a connector with the
serial adapter (see the read recipe, step 4). Software should still expect dropouts (see below). Since 2026-12-27 the PC chassis
is bonded to the tape drive's external enclosure; whether that ends the dropouts during motion is still to be
measured.

## The read recipe

1. **Prime the drive for the cartridge** (after every power-up or cartridge change): SCSI rewind, read one
   block, rewind (`mt -f /dev/nst0 rewind; dd if=/dev/nst0 bs=… count=1; mt rewind`). This sets the motor
   speed index (`$2880` = `$205E`) **and** the read channel for the format, and makes the drive identify the
   cartridge. Without it the tape runs at the wrong speed or the read channel is set for another format and
   nothing decodes ([SERVICE_PORT.md › Speed index matters](SERVICE_PORT.md#speed-index-matters-2026-12-11)).
   Check after priming: `$2880 == $205E` (5 or 6 on QIC-120, depending on the cartridge), `$3713` = last track
   index (14 → QIC-120, 15 tracks; 17 → QIC-150). If the one-block read fails (with read retries at 1 it did on
   a cartridge whose speed index differed from the previous one's) `$2880` keeps the old value: write `$205E`
   into it (`svcport.py speed fix --yes`); an 8 s pass then decoded normally.
2. **Unlock the service port**: send `8E 55 00 AA FF 5F A0 93 6C` → reply `00`. It stays unlocked until reset.
   Protocol summary below; full table in [SERVICE_PORT.md](SERVICE_PORT.md).
3. **Position the head** (tape stopped): `$D7` register call of `$7A59` with A = offset (0 = centre), then of
   `$7ACF` with A = track. Poll until stepper `$2009` (16-bit) equals the expected step. Even tracks read
   forward (BOT → EOT), odd tracks in reverse.
4. **Start the capture before the tape moves**, and wait until data is flowing:
   `sigrok-cli -d fx2lafw --config samplerate=16m --channels D0,D1,D2,D3,D4 --continuous -O binary -o FILE`
   - **16 MHz**: 24 MHz overflows while the motor runs.
   - **Keep sigrok-cli's stdin open** (a pipe you never write to). With stdin = `/dev/null` it exits at once
     with status 0 and no data.
   - **Give the analyzer and the serial adapter separate USB ports**, the analyzer on a rear port directly on
     the motherboard. With both on one motherboard connector (a 2-port bank on the case), opening the DTECH's
     serial port as a capture started made the capture stop by itself ~1.5 s later, every time; on separate
     rear ports it ran, port open or not (2026-12-27, `tools/sigrok_launch_test.py`). Shared +5 V / ground
     wiring at the connector is the likely path. As a safety margin the app and `service_motion_capture.sh`
     still close the port, start the analyzer, wait for 3 s of samples, then reopen it
     (`svcport.Port.release()` / `reclaim()`; the drive stays unlocked).
   - Binary output is one byte per sample, so the file size gives the sample count (16 MB/s; a whole track
     is ~1.3 GB).
5. **Move**: `$40` = forward, `$41` = reverse (deferred; reply after ~325 ms, at speed). `$42` = stop. These
   use the drive's own BOT/EOT zone checks; the drive **stops by itself** at BOT and EOT.
6. **While moving, poll the position counter** `$3563` (signed 32-bit, big-endian, 4 peeks): −120 at BOT,
   about **590 counts/s** at read speed (≈ 2.7 counts per block), up forward, down in reverse.
   - Read it twice and take a third read if they differ: the byte-wise read can tear across a carry.
   - The drive has stopped at an end when the counter stands still (1 s is plenty).
   - **At BOT the port goes quiet for ~30 s** while the drive does its BOT handling; keep retrying (with a BREAK
     after framing errors, as `svcport.py` does).
   - Also watch the capture process: if it exits while the tape moves, send `$42` at once.
7. **Stop the capture**, then decode:
   `python3 -m qicflux run FILE --samplerate 16e6 --channel 0 --edges rising --format qic120 -o out.tap --report out.blocks.jsonl`
   (`FILE:rev` for a capture read against the track's direction; several captures of one tape merge).

A whole QIC-120 track is ~75 s of motion. Rest the tape between passes (the app uses 20 s, 30 s before a
direction change).

## Service-port protocol in brief

- First byte after reset must be `$8E` (unlock); anything else gets `$94`.
- **Command byte, then `00` ack, then argument bytes** (16-bit values **low byte first**), then the reply:
  status `00` = OK, data replies are `00` followed by the data.
- Peek: `C1` → `00`, `lo hi` → `00 byte` (current bank). `D4` = peek with bank. Poke: `C0 lo hi data`.
- Errors: `81` unknown command, `85` previous deferred command still running, `87` bad argument,
  `82`/`92` not allowed now, `8A` refused. After `80/84/86/8F` (overrun/framing) the firmware ignores input
  until a **BREAK**.
- **`$D7` call with registers** (11 argument bytes, send order): target lo, target hi, bank, Y lo, Y hi,
  X lo, X hi, A, B, CCR-set mask, CCR-clear mask. Reply `00` + 8 register bytes + 1 byte. Deferred.
  `svcport.Port.call(addr, bank, a=…)` wraps it.

## Key numbers (QIC-120 cartridge, firmware 07:08)

| Item | Value |
| --- | --- |
| Bit cell | 833 ns nominal (834.2 measured, speed 99.9 %) |
| First block after starting at BOT | ~1.57 s of capture (lead-in ≈ 860 counts) |
| Blocks per second | ~220–260 |
| Head offset unit (`$3714`) | 38/16 = **2.375 stepper steps** per firmware unit |
| Track centres (steps) | 0:1733 1:1689 2:2058 3:2014 4:1652 5:1607 6:1977 7:1933 8:1814 9:1770 10:1896 11:1851 12:2139 13:2095 14:1570 |
| Usable head-offset window | ±8 units on a tape with blank neighbour tracks; use **±4** (the firmware's own retry range) on full tapes |
| Prime state | `$2880` = `$205E`: 5 on the QIC-120 scratch cartridge; **6 on another QIC-120 cartridge** (bit cell 693 ns, tape ~20 % faster; 2026-12-27) |

RAM map used: `$0066` current track · `$2009` stepper now · `$36FF` stepper target · `$3711` head offset
(1/16 step) · `$3713` last track · `$3714` offset unit · `$3719` track-centre table · `$3563` position ·
`$2016` zone (3 at BOT) · `$205E`/`$2880` speed index · `$007D` bit 4 = direction.

## Writing the software: what to plan for

- **Capture dropouts.** Keep what the partial capture holds, stop the tape, restart the capture, carry on
  in the same direction from where the tape stopped. Then treat block numbers missing between good blocks
  as damage to re-read. (`qicrecover/engine.py: _pass`, `_mark_missing`.)
- **Blocks that never appear.** A block whose header is unreadable leaves no trace in the decode; only the
  gap in block numbers shows it.
- **Rewritten blocks.** A block that failed the drive's read-after-write check is written again further on;
  the first copy reads bad, the second good.
- **Real track length is longer than the nominal estimate**: let the drive's own stop define EOT.
- **CPU baseline (x86):** numpy ≥ 2.4 and PySide6 ≥ 6.10 wheels need x86-64-v2 (SSE4.2); see
  [RECOVERY_APP.md › Install](RECOVERY_APP.md#install-ubuntudebian).

## Where things are

| Path | What |
| --- | --- |
| [`tools/svcport.py`](../tools/svcport.py) | service-port client: unlock, peek/dump, motion, speed, head (status/offset/seek) |
| [`qicrecover/real.py`](../qicrecover/real.py) | complete drive backend: prime, capture, motion, end detection, counter, head, decode |
| [`qicflux/`](../qicflux) | decoder: flux → GCR → blocks → SIMH `.tap`, tracking PLL, multi-pass repair |
| [`scripts/service_motion_capture.sh`](../scripts/service_motion_capture.sh) | one captured service-controlled pass (env `PORT`, `HEAD_OFFSET`) |
| [`scripts/service_pass_pair.sh`](../scripts/service_pass_pair.sh) | forward pass, rest, reverse pass |
| [`tools/counter_watch.py`](../tools/counter_watch.py), [`tools/capture_soak.py`](../tools/capture_soak.py) | measure the counter in motion; soak-test the capture |
| [`tools/analyzer_check.py`](../tools/analyzer_check.py) | check the analyzer hookup against the recorded idle pattern (tape stopped) |
| [SERVICE_PORT.md](SERVICE_PORT.md) | protocol, command table, RAM map, motion and head findings |
| [READ_STRATEGY.md](READ_STRATEGY.md) | how to read damaged cartridges; head-offset sweeps |
| [RECOVERY_APP.md](RECOVERY_APP.md) | the qicrecover wizard (uses all of the above) |
| [DESIGN.md](DESIGN.md), [FIRST_CAPTURE.md](FIRST_CAPTURE.md) | tape format facts, first captures, decoder design |

## Open questions

- Other firmware revisions: addresses above are from rev 07:08 and may differ.
- Header pins 4, 8 and 10 are not identified.
- A slower tape speed index for gentler re-reads is untested.
- Head stepping while the tape moves is untested.
