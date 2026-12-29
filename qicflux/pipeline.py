"""Streaming decode: flux chunks -> blocks, with carry-over so blocks spanning chunk edges survive."""
from __future__ import annotations

import csv
from typing import Iterable, List, Optional

import numpy as np

from . import formats as F
from .blocks import BlockDecoder, find_markers
from .pll import recover, estimate_cell
from .dpll import recover_dpll
from .blocks import decode_payload_at, crc_ok_payload

CARRY_TRANSITIONS = 20000


def robust_cell(t: np.ndarray, nominal: float, windows: int = 24, n: int = 20000) -> float:
    """Median of per-window 1T estimates seeded with the nominal cell, so run-in noise, tape
    acceleration or erased stretches at the start of a capture cannot skew the estimate."""
    d = np.diff(t).astype(float)
    ests = []
    for st in np.linspace(0, max(0, len(d) - n), windows).astype(int):
        seg = d[st:st + n]
        try:
            c = estimate_cell(seg, nominal)
        except ValueError:
            continue
        k = np.rint(seg / c)
        fit = np.mean((k >= 1) & (k <= 3) & (np.abs(seg / c - k) < 0.25))
        if 0.75 * nominal < c < 1.25 * nominal and fit > 0.8:
            ests.append(c)
    return float(np.median(ests)) if ests else estimate_cell(d[:200000], nominal)   # > one QIC-525 block (10.3 kbit -> ~6.5k transitions)


# Retry ladder for CRC-bad blocks: phase-tracking PLL at increasing loop gains (alpha, beta).
LADDER = ((0.05, 0.001), (0.08, 0.002), (0.12, 0.004), (0.2, 0.01), (0.3, 0.02))


def retry_block(t: np.ndarray, b, fmt: F.Fmt, dec, cell: float) -> None:
    """Re-decode one CRC-bad block with the tracking PLL.  On a CRC pass the block is fixed in place
    (source 'dpll-retry'); otherwise aligned readings (<= 5 GCR errors) are kept in b.alt for the
    multi-pass repair in assemble.py."""
    c = b.cell_ticks or cell
    dur = fmt.payload_bits * c
    # integer keys: a float key makes numpy convert the whole chunk (~8M ticks) to float64 on every call,
    # which made retries of a damaged track take minutes (2026-12-27)
    i0 = int(np.searchsorted(t, np.int64(b.start_tick - 600 * c)))
    i1 = int(np.searchsorted(t, np.int64(b.start_tick + dur + 600 * c)))
    w = t[i0:i1]
    if len(w) < 1000:
        return
    for a, be in LADDER:
        bo = recover_dpll(w, c, alpha=a, beta=be)
        st = find_markers(bo.bits)
        if len(st) == 0:
            continue
        tt = np.interp(st, bo.one_pos, bo.one_tick)
        k = int(np.argmin(np.abs(tt - b.start_tick)))
        if abs(tt[k] - b.start_tick) > 0.3 * dur:
            continue
        r = decode_payload_at(bo.bits, int(st[k]), fmt)
        if r is None:
            continue
        payload, mask = r
        if crc_ok_payload(fmt, payload, b.crc_kx):
            n = fmt.data_len
            b.data, b.ctl = payload[:n], payload[n:n + fmt.ctl_len]
            b.crc_stored = int.from_bytes(payload[n + fmt.ctl_len:], "big")
            b.payload, b.mask, b.crc_ok, b.gcr_errors = payload, mask, True, sum(mask)
            b.source = "dpll-retry"
            b.notes.append(f"dpll alpha={a}")
            dec._parse(b, False)
            return
        if sum(mask) <= 5:
            b.alt.append((payload, mask))


def decode_capture(chunks: Iterable, fmt: F.Fmt, capture: str = "", reverse: bool = False,
                   cell_hint: Optional[float] = None, heat_csv: Optional[str] = None,
                   heat_window_s: float = 0.25, retry: bool = True, log=print, progress=None) -> List:
    """Decode one capture file.  reverse=True for a track read in the opposite direction to how it
    was written (forced-read mode only - in normal drive operation the data arrive in recording order).
    progress(fraction): called after each chunk with the fraction of the capture decoded (0..1), when the
    importer reports it (sigrok binary files do)."""
    dec = BlockDecoder(fmt, capture)
    out = []
    carry = np.zeros(0, dtype=np.int64)
    tick_hz = None
    cell = cell_hint
    heat_rows = []
    all_chunks = list(chunks) if reverse else chunks
    if reverse:
        # reverse time: mirror timestamps so the decoder sees the bitstream in recording order
        allt = np.concatenate([c.ticks for c in all_chunks])
        tick_hz = all_chunks[0].tick_hz
        allt = (allt[-1] - allt[::-1])
        step = 8 * 1024 * 1024
        all_chunks = [type(all_chunks[0])(allt[i:i + step], tick_hz, {}) for i in range(0, len(allt), step)]
    n_chunks = len(all_chunks) if reverse else None
    it = iter(all_chunks)
    nxt = next(it, None)
    k = 0
    while nxt is not None:
        ch, nxt = nxt, next(it, None)
        k += 1
        final = nxt is None
        tick_hz = ch.tick_hz
        t = np.concatenate((carry, ch.ticks))
        if len(t) < 64 and not final:
            carry = t
            continue
        if len(t) < 64:
            break
        if cell is None:
            nominal = fmt.cell_s * tick_hz
            cell = robust_cell(t, nominal)
            log(f"{capture}: bit cell {cell:.2f} ticks = {cell / tick_hz * 1e9:.1f} ns "
                f"(nominal {fmt.name} {nominal / tick_hz * 1e9:.1f} ns, speed {nominal / cell * 100:.1f} %)")
        bo = recover(t, cell)
        starts = find_markers(bo.bits)
        if not final and len(t) > CARRY_TRANSITIONS:
            # blocks starting inside the carry region are decoded again with the next chunk
            limit_bit = bo.one_pos[len(t) - CARRY_TRANSITIONS - 1]
            starts = starts[starts < limit_bit]
            carry = t[-CARRY_TRANSITIONS:]
        else:
            carry = np.zeros(0, dtype=np.int64)
        blks = dec.decode(bo.bits, starts, bo.one_pos, bo.one_tick, bo.cell, bo.err)
        if retry:
            for b in blks:
                if not b.crc_ok:
                    retry_block(t, b, fmt, dec, cell)
        out.extend(blks)
        if progress is not None:
            frac = k / n_chunks if n_chunks else ch.meta.get("done")
            if frac is not None:
                progress(float(frac))
        if heat_csv:
            heat_rows += _heat(bo, blks, tick_hz, heat_window_s)
    if heat_csv and heat_rows:
        with open(heat_csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_s", "transitions", "cell_ns", "phase_rms", "violations_pct", "blocks", "crc_ok"])
            for r in sorted(set(heat_rows)):
                w.writerow(r)
    good = sum(b.crc_ok for b in out)
    nre = sum(b.source == "dpll-retry" for b in out)
    log(f"{capture}: {len(out)} blocks found, {good} CRC-good ({nre} via tracking-PLL retry), "
        f"CRC variant {dec.crcv.name}")
    return out


def _heat(bo, blks, tick_hz, win_s):
    if len(bo.one_tick) == 0:
        return []
    t = bo.one_tick / tick_hz
    bins = np.floor(t / win_s).astype(np.int64)
    rows = []
    bt = np.array([b.start_tick / tick_hz for b in blks]) if blks else np.zeros(0)
    bok = np.array([b.crc_ok for b in blks]) if blks else np.zeros(0, bool)
    for w in np.unique(bins):
        m = bins == w
        kk = bo.k[m]
        inb = (np.floor(bt / win_s) == w) if len(bt) else np.zeros(0, bool)
        rows.append((round(w * win_s, 3), int(m.sum()), round(float(np.median(bo.cell[m]) / tick_hz * 1e9), 1),
                     round(float(np.sqrt(np.mean(bo.err[m] ** 2))), 3),
                     round(float(np.mean(kk > 3) * 100), 3), int(inb.sum()), int(bok[inb].sum()) if len(bt) else 0))
    return rows


def decode_clocked(chunks, fmt: F.Fmt, capture: str = "", log=print) -> List:
    """Decode a bitstream recovered by the drive's own data separator (RCLK + read data).
    Useful to identify tap points and as an independent cross-check of the flux decode."""
    from .pll import Bits
    dec = BlockDecoder(fmt, capture)
    out = []
    carry_b = np.zeros(0, np.uint8)
    carry_t = np.zeros(0, np.int64)
    CARRY = fmt.payload_bits + 2000
    for bits, ticks in chunks:
        b = np.concatenate((carry_b, bits))
        t = np.concatenate((carry_t, ticks))
        pos = np.arange(len(b), dtype=np.int64)
        z = np.zeros(len(b))
        bo = Bits(b, pos, t, z + 1, z, np.ones(len(b), np.int64))
        starts = find_markers(b)
        starts = starts[starts < max(0, len(b) - CARRY)]
        out += dec.decode(b, starts, pos, t, bo.cell, bo.err)
        carry_b, carry_t = b[-CARRY:], t[-CARRY:]
    # final tail
    if len(carry_b):
        pos = np.arange(len(carry_b), dtype=np.int64)
        z = np.zeros(len(carry_b))
        out += dec.decode(carry_b, find_markers(carry_b), pos, carry_t, z + 1, z)
    log(f"{capture}: clocked decode {len(out)} blocks, {sum(b.crc_ok for b in out)} CRC-good")
    return out
