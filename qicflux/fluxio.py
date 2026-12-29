"""Flux capture importers.

Every importer yields FluxChunk objects: absolute transition timestamps in integer ticks plus the tick rate.
Chunking keeps memory bounded: a 100 s QIC-525 track holds ~150 M transitions.

Supported inputs
  * sigrok/PulseView "binary" output (-O binary): one sample per `unitsize` bytes, channel = bit index.
    This is what a $10 FX2LP (fx2lafw) analyzer produces - the same path Dmitry Brant used.
  * QFX: the packet format produced by the Teensy 4.1 capture firmware in this kit (see docs/QFX.md).
  * Plain text/CSV: one transition time (seconds) per line, e.g. exported from a scope or Saleae.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from typing import Iterator, Optional

import numpy as np


@dataclass
class FluxChunk:
    ticks: np.ndarray          # int64 absolute transition times
    tick_hz: float
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------- sigrok binary
def read_sigrok_binary(path: str, samplerate: float, channel: int = 0, unitsize: int = 1,
                       edges: str = "both", chunk_samples: int = 64 * 1024 * 1024) -> Iterator[FluxChunk]:
    """Read a raw sigrok binary sample file and yield transition timestamps (ticks = sample index).

    edges: 'both'   - every level change is a flux transition (tap is an NRZ / toggle signal)
           'rising' - only 0->1 (tap is one pulse per flux transition, e.g. RPLSTST if it is a pulse train)
           'falling'
    """
    dtype = {1: np.uint8, 2: np.uint16, 4: np.uint32}[unitsize]
    mm = np.memmap(path, dtype=dtype, mode="r")
    n = len(mm)
    prev = None
    for start in range(0, n, chunk_samples):
        s = (np.asarray(mm[start:start + chunk_samples]) >> channel) & 1
        s = s.astype(np.int8)
        if prev is None:
            prev = s[0]
        d = np.diff(np.concatenate(([prev], s)))
        if edges == "both":
            idx = np.nonzero(d)[0]
        elif edges == "rising":
            idx = np.nonzero(d > 0)[0]
        else:
            idx = np.nonzero(d < 0)[0]
        prev = s[-1]
        # idx[k] refers to sample start+idx[k] (the first sample at the new level)
        yield FluxChunk((idx + start).astype(np.int64), float(samplerate),
                        {"source": "sigrok", "path": path, "channel": channel,
                         "done": min(start + chunk_samples, n) / n if n else 1.0})


# ---------------------------------------------------------------- QFX
QFX_MAGIC = b"QFX1"
PKT_SYNC = 0xA5
PKT_FLUX = 0x01      # payload: u16 LE deltas; 0x0000 escape -> next two u16 = u32 delta (lo, hi)
PKT_AUX = 0x02       # payload: repeated <u32 tick_lo, u32 tick_hi, u32 gpio_state>
PKT_SYNCBITS = 0x03  # payload: bytes clocked in from RDDATA on RCLK (MSB first)
PKT_TEXT = 0x04      # payload: UTF-8 log line from firmware
PKT_OVERRUN = 0x05   # payload: u32 count of dropped flux words (capture buffer overrun)
PKT_FLUXBASE = 0x06  # payload: u64 absolute tick of the edge that the next PKT_FLUX deltas start from
PKT_CAPT16 = 0x07    # payload: raw u16 LE QuadTimer capture values, one per edge (free-running 16-bit counter)
PKT_BEACON = 0x08    # payload: <u32 edges_total, u64 cpu_cycles, u16 counter> - sent every ~200 us; resolves 16-bit wraps


def write_qfx_header(f, meta: dict) -> None:
    js = json.dumps(meta).encode()
    f.write(QFX_MAGIC + struct.pack("<I", len(js)) + js)


def _decode_u16_deltas(payload: bytes) -> np.ndarray:
    w = np.frombuffer(payload, dtype="<u2").astype(np.int64)
    esc = np.nonzero(w == 0)[0]
    if len(esc) == 0:
        return w
    keep = np.ones(len(w), dtype=bool)
    out = w.copy()
    for e in esc:
        if e + 2 < len(w):
            out[e] = w[e + 1] | (w[e + 2] << 16)
            keep[e + 1] = keep[e + 2] = False
    return out[keep]


def _resolve_capt16(capt: np.ndarray, beacons: list, tick_hz: float, cpu_hz: float,
                    margin: int = 4096) -> np.ndarray:
    """u16 capture values -> absolute int64 ticks.

    Beacon k = (a_k, cyc_k, cnt_k): a_k = edges DMA'd so far, cyc_k = CPU cycle counter and
    cnt_k = live 16-bit timer value, all sampled together (counter first, then DMA count).
    1. Unwrap the beacon counter values into absolute ticks T_k using the CPU-cycle clock
       (exact as long as the CPU clock estimate is better than +/-32768 ticks between beacons).
    2. Edges get absolute times by delta accumulation (mod 65536).  Any edge with index >= a_k
       happened after beacon k, so it must satisfy t >= T_k - margin; where it does not, whole
       wraps (65536) are added - this repairs gaps of any length (track turnarounds, stops).
    """
    c = capt.astype(np.int64)
    if not beacons:
        d = np.concatenate(([0], np.diff(c) % 65536))
        d[1:][d[1:] == 0] = 65536
        return c[0] + np.cumsum(d)
    a = np.array([x[0] for x in beacons], dtype=np.int64)
    cyc = np.array([x[1] for x in beacons], dtype=np.float64)
    cnt = np.array([x[2] for x in beacons], dtype=np.int64)
    r = tick_hz / cpu_hz
    T = np.zeros(len(a), dtype=np.int64)
    T[0] = cnt[0]
    for k in range(1, len(a)):
        est = T[k - 1] + (cyc[k] - cyc[k - 1]) * r
        base = int(round(est)) - ((int(round(est)) - cnt[k]) % 65536)
        T[k] = base if est - base <= 32768 else base + 65536
    # first edge: after the last beacon with a_k == 0
    k0 = int(np.searchsorted(a, 0, side="right") - 1)
    k0 = max(k0, 0)
    first = T[k0] + ((c[0] - cnt[k0]) % 65536)
    d = np.concatenate(([first], np.diff(c) % 65536))
    d[1:][d[1:] == 0] = 65536
    t = np.cumsum(d)
    extra = 0
    for k in range(len(a)):
        i = int(a[k])
        if i <= 0 or i >= len(t):
            continue
        need = T[k] - margin - (t[i] + extra)
        if need > 0:
            add = int(-(-need // 65536)) * 65536
            extra += add
            t[i:] += extra          # apply accumulated correction from here on
            extra = 0
    _resolve_capt16.beacon_ticks = (cyc, T)
    return t


def read_qfx(path: str, chunk_transitions: int = 8 * 1024 * 1024) -> Iterator[FluxChunk]:
    with open(path, "rb") as f:
        if f.read(4) != QFX_MAGIC:
            raise ValueError("not a QFX file")
        (hl,) = struct.unpack("<I", f.read(4))
        meta = json.loads(f.read(hl))
        tick_hz = float(meta.get("tick_hz", 150e6))
        cpu_hz = float(meta.get("cpu_hz", 600e6))
        body = f.read()
    pos, t = 0, 0
    pend: list = []
    capt: list = []
    beacons: list = []
    aux, overruns, text = [], 0, []
    n = len(body)
    while pos + 4 <= n:
        if body[pos] != PKT_SYNC:
            pos += 1                      # resync on garbage
            continue
        typ = body[pos + 1]
        (ln,) = struct.unpack_from("<H", body, pos + 2)
        pl = body[pos + 4: pos + 4 + ln]
        pos += 4 + ln
        if typ == PKT_FLUX:
            d = _decode_u16_deltas(pl)
            ts = t + np.cumsum(d)
            if len(ts):
                t = int(ts[-1])
            pend.append(ts)
        elif typ == PKT_CAPT16:
            capt.append(np.frombuffer(pl, dtype="<u2"))
        elif typ == PKT_BEACON:
            e, cyc, cnt = struct.unpack_from("<IQH", pl, 0)
            beacons.append((e, cyc, cnt))
        elif typ == PKT_FLUXBASE:
            (t,) = struct.unpack_from("<Q", pl, 0)
        elif typ == PKT_AUX:
            for i in range(0, len(pl) - 11, 12):      # CPU-cycle timestamps; mapped to ticks below
                lo, hi, st = struct.unpack_from("<III", pl, i)
                aux.append((lo | (hi << 32), st))
        elif typ == PKT_OVERRUN:
            overruns += struct.unpack_from("<I", pl, 0)[0]
        elif typ == PKT_TEXT:
            text.append(pl.decode(errors="replace"))
    meta = {"source": "qfx", **meta, "aux": aux, "overruns": overruns, "text": text, "beacons": beacons}
    if overruns:
        print(f"WARNING: {path}: capture reported {overruns} dropped edges (USB too slow?)")
    if capt:
        ticks = _resolve_capt16(np.concatenate(capt), beacons, tick_hz, cpu_hz)
        if aux and len(beacons) >= 2:
            bc, bt = _resolve_capt16.beacon_ticks
            ac = np.array([x[0] for x in aux], dtype=np.float64)
            meta["aux_ticks"] = list(zip(np.interp(ac, bc, bt).astype(np.int64).tolist(), [x[1] for x in aux]))
    elif pend:
        ticks = np.concatenate(pend)
    else:
        return
    for i in range(0, len(ticks), chunk_transitions):
        yield FluxChunk(ticks[i:i + chunk_transitions], tick_hz, meta)


# ---------------------------------------------------------------- text
def read_text_times(path: str, tick_hz: float = 1e9) -> Iterator[FluxChunk]:
    t = np.loadtxt(path, delimiter=",", usecols=0, ndmin=1, comments="#")
    yield FluxChunk(np.rint(t * tick_hz).astype(np.int64), tick_hz, {"source": "text", "path": path})


def open_flux(path: str, fmt_hint: Optional[str] = None, **kw) -> Iterator[FluxChunk]:
    if path.endswith(".qfx") or fmt_hint == "qfx":
        return read_qfx(path)
    if path.endswith((".csv", ".txt")) or fmt_hint == "text":
        return read_text_times(path, kw.get("tick_hz", 1e9))
    if "samplerate" not in kw:
        raise ValueError("sigrok binary input needs --samplerate")
    return read_sigrok_binary(path, kw["samplerate"], kw.get("channel", 0), kw.get("unitsize", 1),
                              kw.get("edges", "both"), kw.get("chunk_samples", 64 * 1024 * 1024))


# ---------------------------------------------------------------- clocked (drive's own data separator)
def read_sigrok_clocked(path: str, samplerate: float, clk_ch: int, data_ch: int, unitsize: int = 1,
                        edge: str = "rising", invert: bool = False, nrzi: bool = False,
                        chunk_samples: int = 64 * 1024 * 1024):
    """Sample a data line on each edge of the drive's read clock (e.g. RDTST on RCLK from the
    service header).  Yields (bits, tick_of_each_bit) chunks.  If the data line is an NRZ level
    rather than one pulse per '1', pass nrzi=True (a '1' = level change)."""
    dtype = {1: np.uint8, 2: np.uint16, 4: np.uint32}[unitsize]
    mm = np.memmap(path, dtype=dtype, mode="r")
    prev_c = prev_d = None
    for start in range(0, len(mm), chunk_samples):
        s = np.asarray(mm[start:start + chunk_samples])
        c = ((s >> clk_ch) & 1).astype(np.int8)
        d = ((s >> data_ch) & 1).astype(np.uint8)
        if prev_c is None:
            prev_c = c[0]
        dc = np.diff(np.concatenate(([prev_c], c)))
        idx = np.nonzero(dc > 0 if edge == "rising" else dc < 0)[0]
        prev_c = c[-1]
        bits = d[idx]
        if invert:
            bits ^= 1
        if nrzi:
            lv = bits
            first = lv[0] if prev_d is None else prev_d
            bits = (np.diff(np.concatenate(([first], lv))) != 0).astype(np.uint8)
            prev_d = lv[-1] if len(lv) else prev_d
        yield bits, (idx + start).astype(np.int64)
