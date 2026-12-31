# Roadmap

Ideas that are worth doing but are parked, with what each would need.

## Inspect in place

Position the tape so a suspect stretch sits at the head, take the cartridge out to look at that stretch (it is
the part of the tape visible at the cartridge's front opening), put the cartridge back without the tape moving,
and carry on.

**Blocked by the drive firmware.** The TDC 4000 SCSI-2 specification (423042, May 97, Mode Select page 20h,
byte 6 "Load Function") says the drive always performs a physical load, moving the tape to BOT, every time a
cartridge is inserted. Load Function 02 ("no Auto Load, no Auto Retension") only stops the drive accepting media
commands until a LOAD; the rewind still happens. So with today's firmware every inspection costs a rewind, and
the app would have to re-run Setup and re-reference its positions afterwards (which it can: positions are
re-referenced from block numbers on every pass).

**What it would take:** find the insertion handler in the 4100 (07:08) and SLR5 (09:38) firmware (cartridge
sensor → load sequence) and a way to skip its BOT move: a firmware change, so it needs a tested flash recovery
path first (see [RECOVERY_4120.md](RECOVERY_4120.md)). Possibly a RAM patch through the service port ($C0 poke)
instead of a flash write, if the handler checks a RAM flag. Positioning a chosen block at the head is the easy
part, and it is built: **Move tape here** in the app (2026-12-31), which reports the coast after the stop.

## Pico edge-timestamp capture

Replace the FX2 logic analyzer, whose captures still drop out a few times per long pass (sigrok-cli ends with
SR_DF_END, no USB error; not disk stalls, since `/dev/shm` did not help). A Raspberry Pi Pico's PIO can
timestamp flux edges and stream intervals over USB at a fraction of the data rate. Interim things to try first:
`--rate 12m`, a powered USB hub, a ferrite on the analyzer cable.

## TDC 4120 recovery

The 4120 (firmware 08:01) is bricked; everything known is in [RECOVERY_4120.md](RECOVERY_4120.md). Kept powered
off until the recovery is fully mapped.
