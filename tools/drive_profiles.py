"""Firmware-specific service-port addresses, per drive firmware revision.

The service-port protocol (unlock key, command numbers, argument layout) is the same on the TDC 4100 (07:08)
and the SLR5 (09:38); only the RAM layout and routine addresses moved. Each profile maps the names used by
svcport.py and qicrecover/real.py to that firmware's addresses. Nothing here is written to the drive.

The revision is read through the service port from the image header: bank 0 $4011-$4016 holds "=07:08" /
"=09:38" (header "TANDBERG TDC 4100=07:08CREATED..." / "TANDBERG TDC 4402=09:38CREATED...").

SLR5 09:38 addresses found 2026-12-28 by matching the 07:08 routines byte for byte (dumps of bank 0/1
$1000-$1FFF and $4000-$FFFF): see docs/SLR5.md.
"""

REV_ADDR, REV_LEN = 0x4011, 6

PROFILES = {
    "=07:08": dict(
        name="TDC 4100 rev 07:08",
        asic=(0x0800, 0x08FF),
        pos=0x3563,              # signed 32-bit tape position counter (tachometer)
        speed_now=0x2880,        # speed index the next motor start uses
        speed_fmt=0x205E,        # this cartridge's read speed index
        prime_speed="fmt",       # after the prime read, the read speed is speed_fmt (poked if the read failed)
        speed_range=(1, 6),      # valid speed indices (QIC-120 scratch tape 5, another QIC-120 cartridge 6)
        head_offset=0x3711,      # head offset, sixteenths of a step (16-bit)
        last_track=0x3713,       # last track index (14 = QIC-120, 17 = QIC-150)
        offset_unit=0x3714,      # one offset unit, sixteenths of a step
        track_table=0x3719,      # track-centre table, 16-bit entries, sixteenths of a step
        stepper=0x2009,          # stepper position now
        stepper_target=0x36FF,   # stepper target of the last seek
        track=0x0066,            # current track
        flags_adj=0x0064,        # b0/b3 change the seek path (table adjustment)
        flags_remap=0x0068,      # b7: track remap
        flags_head=0x007E,       # b1: write-head offset, b0
        set_offset=0x7A59,       # bank 1: A = units -> head_offset = A * offset_unit
        seek=0x7ACF,             # bank 1: A = track -> seek with the offset applied
        seek_adjust=0,           # sixteenths added on even tracks (subtracted on odd) by the read seek path
        odd_masks={"adj": 0x09, "head": 0x02, "remap": 0x80},   # flag bits that change the seek path
        image="TDC4100_rev07-08_SN41413055_rbid6.bin",
    ),
    "=09:38": dict(
        name="SLR5 (TDC 4402) rev 09:38",
        asic=(0x0400, 0x04FF),
        pos=0x28B9,
        speed_now=0x28BE,
        speed_fmt=0x2060,
        prime_speed="drive",     # keep the speed the drive used for its own read (2060 can differ: COBOL 14 vs 12)
        speed_range=(1, 15),     # not mapped yet: QIC-120 scratch tape read at 12, 14 at power-up; 0 = not read yet
        head_offset=0x35B5,
        last_track=0x35B7,
        offset_unit=0x35B8,
        track_table=0x35BD,
        stepper=0x2009,
        stepper_target=0x35A3,
        track=0x0065,
        flags_adj=0x0063,
        flags_remap=0x0067,
        flags_head=0x007E,
        set_offset=0x8058,
        seek=0x80CE,
        # $8393, always on the read path (no $63 b0 gate as in 07:08): with $7E b2 set and $63 b0/b1 clear,
        # even tracks -73, odd tracks +73 sixteenths (~4.6 steps). Seen 2026-12-28: track 0 table 1749 ->
        # stepper 1744, track 1 1705 -> 1709.
        seek_adjust=-73,
        odd_masks={"adj": 0x0B, "head": 0x03, "remap": 0x80},
        image="SLR5_rev09-38_SN50377453_cpu.bin",   # flash only: $0000-$0FFF, $2000-$3FFF are FF
    ),
}

DEFAULT = "=07:08"


def detect(port):
    """Read the firmware revision string through an unlocked service port and return (rev, profile).
    Unknown revisions raise: their addresses must be found before the app moves anything."""
    rev = bytes(port.peek(REV_ADDR + i, 0) for i in range(REV_LEN)).decode("ascii", "replace")
    if rev not in PROFILES:
        raise KeyError(f"firmware revision {rev!r} has no address profile (known: {', '.join(PROFILES)})")
    return rev, PROFILES[rev]
