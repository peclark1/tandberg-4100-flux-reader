"""Phase-tracking digital PLL ("flywheel") clock recovery.

Unlike pll.recover() (which quantises every flux interval independently), this keeps a running bit clock:
each bit cell is a window [c, c+p); a flux pulse inside the window makes that cell a '1' and nudges the
clock's phase and period; cells with no pulse are '0' and the clock simply coasts.  A mistimed, missing or
extra pulse therefore costs at most a bit error - the cell count (and with it the byte alignment of the
rest of the block) is preserved.  This is how the drive's own data separator rides through dropouts.

Loop: phase gain `alpha` (fraction of the phase error applied to the next window start) and frequency
gain `beta` (fraction applied to the period), period clamped to +/- `tol` of the nominal cell.  A gap of
more than `resync_cells` empty cells (tape stopped, splice, erased area) restarts the loop at the next pulse.

numba is used when available (~50x faster); a pure-Python fallback is kept so the package has no hard
dependency on it.
"""
from __future__ import annotations

import numpy as np

from .pll import Bits, estimate_cell

try:
    from numba import njit
except ImportError:  # pragma: no cover
    def njit(*a, **k):
        def deco(f):
            return f
        return deco if not (a and callable(a[0])) else a[0]


@njit(cache=True)
def _dpll(t, p0, alpha, beta, tol, resync_cells, bits, one_pos, one_cell, one_err, one_tick):
    n = t.shape[0]
    pmin = p0 * (1.0 - tol)
    pmax = p0 * (1.0 + tol)
    p = p0
    c = t[0] - 0.5 * p          # first pulse sits in the middle of cell 0
    nb = 0                      # bits emitted
    m = 0                       # pulses accepted
    last_cell_with_pulse = -1
    for i in range(n):
        x = t[i]
        if x < c:
            # arrives before the current window opens -> belongs to the previous ('1') cell: extra pulse
            continue
        # cells that end before this pulse: emit zeros
        k = 0
        while x >= c + p:
            c += p
            k += 1
            if k > resync_cells:
                break
        if k > resync_cells:
            # long gap: coast no further, restart the clock on this pulse
            for _ in range(8):           # mark the discontinuity with a short zero run
                bits[nb] = 0
                nb += 1
            c = x - 0.5 * p
            k = 0
        else:
            for _ in range(k):
                bits[nb] = 0
                nb += 1
        # pulse lands in the current cell [c, c+p)
        e = x - (c + 0.5 * p)               # phase error, ticks
        bits[nb] = 1
        one_pos[m] = nb
        one_cell[m] = p
        one_err[m] = e / p
        one_tick[m] = x
        m += 1
        last_cell_with_pulse = nb
        nb += 1
        p += beta * e
        if p < pmin:
            p = pmin
        elif p > pmax:
            p = pmax
        c += p + alpha * e                  # next window start, phase-corrected
    return nb, m


def recover_dpll(ticks: np.ndarray, cell_guess: float | None, alpha: float = 0.08, beta: float = 0.002,
                 tol: float = 0.25, resync_cells: int = 64) -> Bits:
    t = np.asarray(ticks, dtype=np.float64)
    if len(t) < 2:
        z = np.zeros(0)
        return Bits(np.zeros(0, np.uint8), z.astype(np.int64), z.astype(np.int64), z, z, z.astype(np.int64))
    d = np.diff(t)
    p0 = float(cell_guess) if cell_guess else estimate_cell(d, None)
    cap = int((t[-1] - t[0]) / (p0 * (1 - tol))) + 8 * len(t) // 64 + 64
    bits = np.zeros(cap, dtype=np.uint8)
    one_pos = np.zeros(len(t), dtype=np.int64)
    one_cell = np.zeros(len(t), dtype=np.float64)
    one_err = np.zeros(len(t), dtype=np.float64)
    one_tick = np.zeros(len(t), dtype=np.float64)
    nb, m = _dpll(t, p0, alpha, beta, tol, resync_cells, bits, one_pos, one_cell, one_err, one_tick)
    pos = one_pos[:m]
    k = np.diff(np.concatenate(([pos[0] - 1], pos))) if m else np.zeros(0, np.int64)
    return Bits(bits[:nb], pos, one_tick[:m].astype(np.int64), one_cell[:m], one_err[:m], k.astype(np.int64))
