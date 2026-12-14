# Read strategy for damaged cartridges (draft, 2026-12-11)

![Read strategy: survey, map, plan, gentle re-reads, with interlocks](read-strategy.svg)

Goal: get every recoverable block off a fragile cartridge with the least mechanical stress — no firmware retry
storms, few stops, gentle motion near the ends of the reel — by driving the tape through the service port and
capturing raw flux on every pass.

## Why the stock behaviour is dangerous

On an unrecoverable block the firmware stops, backs up ~65 blocks and re-reads, up to 24 times. Each cycle is
a fast stop/reverse/start. Near the end of a reel this stretches the brake band (especially replacement bands),
can let the tape slip a little on each cycle until the pack goes loose and the tape winds back on itself
("tape salad"). Brake-band damage sits near the start of the tape on all tracks, so a damaged cartridge sets off
these storms on every track.

## Damage types

- **Damaged after writing** (archive tapes): the data was good when written; the band stripped or contaminated
  part of the track later. Signal may be weak or partial rather than absent; varied passes (direction, head
  offset, speed) give independent chances. This is the case that matters.
- **Written over existing damage** (our scratch tape): the drive's read-after-write check rewrote failing blocks
  further on, so some data was never on the damaged spot; what is there may be marginal from the start.

## Process

### 1. Survey — one non-stop pass over every track
- For each track: seek the head, run the whole track in its direction at read speed, capture flux, stop only
  at the track end (where the drive turns around anyway). No retries, no backing up.
- Decode as we go and build a **map**: per track, every block's physical position (drive position counter),
  quality (clean / recovered by PLL retry / GCR errors / bad), and tape-speed stability.
- Order tracks so the good data is secured first; if the cartridge fails mid-way, the most is already saved.

### 2. Plan
- Group bad blocks into **regions** by physical position. Brake-band damage lines up across tracks, so the
  map from the first tracks predicts the bad regions on the rest.
- For each region decide whether a re-read is worth it (what it holds; whether ECC can fill it — QIC-525
  frames correct 2 blocks in 16; QIC-24/120/150 have no ECC).
- Give each region a **wear budget**: a maximum number of passes over it.

### 3. Targeted re-reads, gently
- Approach each region from a run-up distance so speed and the read channel are settled before it; pass
  through without stopping; continue a margin past it; decelerate gently.
- **Rest** between actions (seconds to minutes), as you suggest — for the band, the pack and the motor.
- Alternate **direction** (a reverse pass reads the same flux mirrored; the decoder handles reverse captures),
  and vary **head offset** in small steps (the seek routine supports an offset).
- **Slower passes** over bad regions if the read channel still gives usable pulses at a lower speed index
  (`$2880`); to be measured — slower is gentler, but an inductive head's signal drops with speed.
- Avoid stops and reversals where one reel is nearly empty (near BOT/EOT); plan turnarounds where the pack
  is balanced.
- Stop re-reading a region as soon as its blocks decode (the merge decides; a block is accepted only on a
  unique CRC-consistent solution).

### 4. Safety interlocks (the PC watches the drive during every pass)
- **Slip detection**: compare tape speed from the flux bit rate with the drive's tachometer position counter
  (`$3563`, readable live through the port). A growing mismatch means the tape is slipping — stop gently,
  rest, and do not continue the plan.
- Every motion command logged with time, position and reason; cumulative passes per region recorded.
- Abort conditions: unexpected stop, position not advancing, BOT/EOT zone reached early, analyzer failure
  (already: the tape never moves without a running capture, and is always stopped on exit).

## What exists / what is needed

| Piece | Status |
| --- | --- |
| Non-stop forward motion at the cartridge's read speed, flux capture, decode | working (`service_motion_capture.sh`, `$40`/`$42`, SCSI prime) |
| Multi-pass merge with unique-solution CRC search | working |
| Reverse motion (`$41`) and reverse-capture decoding | firmware command known; decoder supports `:rev`; not yet tried on the drive |
| Live position readout during motion (`$3563`) | peek runs in the SCI interrupt, so it should work while moving — to test |
| Head seek to track N (`$7ACF`) | routine found; needs the register-call command (`$D0`/`$D7`) — next |
| Slower speed index | `$2880` poke works; usable read signal at index 3–4 untested |
| Head offset | offset terms found in `$7ACF` (`$3711`, `$3715`); to be mapped |
| Planner (map → regions → passes) | to write |

## First experiments (scratch tape only)
1. Reverse pass over the first 1,600 blocks; decode as a reverse capture.
2. Poll `$3563` during a forward pass; check position vs block address and bit rate (slip-detection basis).
3. Speed index 4 and 3 over the same stretch: is RPLSTST still decodable?
4. Head seek to track 1 via a register call to `$7ACF`; a reverse pass on track 1 (needs data written there).

## Signal quality and head alignment (planned, 2026-12-13)

**What the current capture can tell us.** Pin 5 (RPLSTST) and RCLK are digital: the read channel has already
turned each flux peak into a pulse, so the capture has the *timing* of transitions but no amplitude. Signal
quality can still be measured from timing, per block and for good blocks too:
- timing jitter (spread of the tracking PLL's phase error);
- missing pulses (the channel only emits a pulse when a peak clears its threshold, so a weak signal drops
  transitions);
- worst-case timing margin (how close the worst transition came to the edge of its window).

**True amplitude needs an analog tap.** The read chain is discrete (see DESIGN.md): an NE592 video amplifier
as the read preamp, then TL714C comparators, with AGC/threshold levels set by the MCU through the MC144111 DAC.
The NE592's differential outputs are pins 4 and 5 (SO-8). Probe points:
[photos/read_preamp_probe_points.jpg](photos/read_preamp_probe_points.jpg). The first check is to watch them on a
scope during a service-port forward pass of the scratch tape and see whether the amplitude dips at the
brake-band damage (blocks ~221-240).

**Head alignment on good tape before a damaged region.** Measure signal quality at several head offsets over
the good stretch just before a region, then read the region at the best offset. This finds where the written
track really is (tape written on another drive, or tape wander). It cannot help with damage across the whole
tape width. Two ways to do it:
- one short pass per offset over the run-up (simple, but more start/stop cycles), or
- stepping the head during a single pass through the run-up (gentler on the tape, but it needs the firmware to
  allow head steps while the tape moves, which is unknown).

**Manual recovery mode.** It opens from any region at any time, not just after the plan. It offers:
- **Measure alignment**: the sweep above, with a chart of quality against offset;
- **Re-read**: with a chosen direction, offset, run-up and number of passes.

The same engine interlocks apply, and passes beyond the region's wear budget need an explicit confirmation.

**First results (2026-12-13).** qicflux now records per block `err_p99`, `violations` (missing pulses) and
`quality` = 100 × (0.5 − err_p99)/0.5 − 8 per missing pulse (`qicflux/quality.py`); they are also written to
`.blocks.jsonl`. On the real captures:
- **Blocks 230/231 fail because of missing pulses** (10 and 13) in the 11 Dec service-port pass; the rest of
  their timing is as clean as their neighbours'. The damage is a sharp local defect, not a weak area.
- **No early warning.** In the 10 Dec whole-tape read the same two blocks scored 36.7 and 35.4 with no missing
  pulses, the same as their neighbours. The defect appeared between the two reads.
- **General wear is visible.** On 10 Dec the score is flat along the tape (median 35.7 → 39.2 per 100 blocks).
  On 11 Dec the first few hundred blocks, the stretch we had read again and again, score lower (29–31),
  rising to 37 further on.
- **Only compare captures at the same sample rate.** 16 MHz sampling adds more timing noise than 24 MHz, so the
  11 Dec pass reads lower overall partly because of the analyzer. Head-alignment sweeps compare offsets
  within one session, so this does not affect them.
- **Per-block noise is about ±2.5 points.** An alignment measurement should therefore average a few dozen
  blocks of run-up per offset.

Status: steps 1 and 3 are done for the simulator. The score is in qicflux, and the manual recovery mode with
the alignment sweep is in qicrecover (see [RECOVERY_APP.md](RECOVERY_APP.md#manual-recovery)). It uses one
pass per offset towards the region and one back, never reaching the damage. On the real drive it waits for
step 2.

Order of work:
1. A timing-quality score in qicflux, validated on the existing captures; the same score in the simulator.
2. On hardware: find the head-step routine, measure the step size, and test stepping while moving.
3. The manual recovery mode and auto-alignment.
4. Optionally, an amplitude tap.
