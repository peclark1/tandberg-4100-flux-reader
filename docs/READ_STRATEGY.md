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
