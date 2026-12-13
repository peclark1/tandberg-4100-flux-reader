"""Per-block timing-quality score: how cleanly a block's flux timing reads, for good blocks too.

The capture is digital (one pulse per flux reversal, after the drive's read channel), so amplitude is not
available.  A weaker or off-track signal shows up in timing instead, the same way floppy tools judge head
alignment from flux histograms:
  * err_p99    - 99th percentile of |phase error| in bit cells.  A pulse is decoded into the right cell
                 while |error| < 0.5, so 0.5 - err_p99 is the block's timing margin.
  * violations - flux intervals longer than 3 cells.  0,2-GCR never has more than two zeros in a row,
                 so these are missing pulses (a peak that did not clear the read threshold) or dropouts.

score() folds them into 0..100: 100 * remaining margin, minus a penalty per missing pulse.  It is a
relative measure - compare blocks of the same tape and drive, e.g. across head offsets or passes.
"""
from __future__ import annotations

VIOLATION_PENALTY = 8.0


def score(err_p99: float, violations: int) -> float:
    margin = max(0.0, (0.5 - err_p99) / 0.5)
    return round(max(0.0, 100.0 * margin - VIOLATION_PENALTY * violations), 1)
