"""Clock recovery for NRZI 0,2-GCR flux.

The 0,2 GCR code limits runs of zeros to two, so every flux interval is nominally 1T, 2T or 3T.
Because every transition re-anchors timing, a run-length quantizer driven by a *local* bit-cell
estimate is sufficient.  The estimate is computed non-causally (centred moving window) and refined
iteratively, which tracks tape-speed variation (spec: +/-6 % short term, +/-2 % long term) better than
a causal hardware PLL and is fully vectorised (fast in numpy).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

KMAX = 15  # longest run we will emit (anything > 3 is a code violation / dropout)


@dataclass
class Bits:
    bits: np.ndarray        # uint8 code bits
    one_pos: np.ndarray     # bit index of each '1' (one per flux interval)
    one_tick: np.ndarray    # absolute tick of each '1'
    cell: np.ndarray        # local bit cell (ticks) per interval
    err: np.ndarray         # phase error per interval in cells (d/T - k)
    k: np.ndarray           # run length per interval


def _movsum(x: np.ndarray, w: int) -> np.ndarray:
    if len(x) == 0:
        return x
    w = max(1, min(w, len(x)))
    c = np.concatenate(([0.0], np.cumsum(x, dtype=np.float64)))
    half = w // 2
    idx = np.arange(len(x))
    lo = np.clip(idx - half, 0, len(x))
    hi = np.clip(idx - half + w, 0, len(x))
    return (c[hi] - c[lo])


def estimate_cell(d: np.ndarray, guess: float | None = None) -> float:
    """Estimate 1T from an interval histogram (1T is the dominant peak: preambles are all-ones)."""
    d = d[(d > 0)]
    if len(d) == 0:
        raise ValueError("no intervals")
    if guess is None:
        lo, hi = np.percentile(d, [1, 99])
        hist, edges = np.histogram(d[(d >= lo) & (d <= hi)], bins=400)
        pk = np.argmax(hist)
        t1 = 0.5 * (edges[pk] + edges[pk + 1])
    else:
        t1 = guess
    # refine: least-squares fit of intervals assigned to 1T/2T/3T
    for _ in range(4):
        k = np.rint(d / t1)
        m = (k >= 1) & (k <= 3) & (np.abs(d / t1 - k) < 0.3)
        if m.sum() < 16:
            break
        t1 = d[m].sum() / k[m].sum()
    return float(t1)


def recover(ticks: np.ndarray, cell_guess: float | None, window: int = 48, iters: int = 3,
            speed_tol: float = 0.25, prev_tick: int | None = None) -> Bits:
    """Turn absolute transition ticks into a code bitstream."""
    t = ticks.astype(np.int64)
    if prev_tick is not None:
        t = np.concatenate(([prev_tick], t))
    d = np.diff(t).astype(np.float64)
    if len(d) == 0:
        z = np.zeros(0)
        return Bits(np.zeros(0, np.uint8), z.astype(np.int64), z.astype(np.int64), z, z, z.astype(np.int64))
    c0 = estimate_cell(d, cell_guess)
    T = np.full(len(d), c0)
    for _ in range(iters):
        k = np.clip(np.rint(d / T), 1, KMAX)
        ok = (k <= 3).astype(np.float64)
        num = _movsum(d * ok, window)
        den = _movsum(k * ok, window)
        Tn = np.where(den > 0, num / np.maximum(den, 1e-9), T)
        T = np.clip(Tn, c0 * (1 - speed_tol), c0 * (1 + speed_tol))
    k = np.clip(np.rint(d / T), 1, KMAX).astype(np.int64)
    err = d / T - k
    pos = np.cumsum(k) - 1
    bits = np.zeros(int(pos[-1]) + 1, dtype=np.uint8)
    bits[pos] = 1
    return Bits(bits, pos, t[1:], T, err, k)
