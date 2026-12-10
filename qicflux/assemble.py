"""Merge decoded blocks (from one or many captures), apply frame ECC, rebuild the logical tape.

Output is a list of logical items: ('record', bytes, flags) | ('tapemark',) | ('setmark',) | ('eod',)
which simh.py serialises to a SIMH .tap image.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional

from . import formats as F
from . import ecc as E


@dataclass
class Item:
    kind: str                     # record | tapemark | setmark | eod
    data: bytes = b""
    bad: bool = False             # contains unrecoverable / missing data
    addrs: List[int] = field(default_factory=list)


def infer_bad_addresses(blocks: List) -> None:
    """A CRC-bad block's address field cannot be trusted.  Re-derive it from its CRC-good
    neighbours in the same capture (time order): if good blocks p and q bracket k bad blocks and
    q - p == k + 1, the bad ones are p+1..q-1.  Otherwise the bad block gets addr -1 (dropped)."""
    by_cap: Dict[str, List] = {}
    for b in blocks:
        by_cap.setdefault(b.capture, []).append(b)
    for lst in by_cap.values():
        lst.sort(key=lambda b: b.start_tick)
        i = 0
        while i < len(lst):
            if lst[i].crc_ok:
                i += 1
                continue
            j = i
            while j < len(lst) and not lst[j].crc_ok:
                j += 1
            run = lst[i:j]
            p = lst[i - 1].addr if i > 0 else None
            q = lst[j].addr if j < len(lst) else None
            for n, b in enumerate(run):
                if p is not None and q is not None and q - p == len(run) + 1:
                    b.addr = p + 1 + n
                elif p is not None and q is None and b.addr == p + 1 + n:
                    pass                                    # one-sided: trust only a self-consistent address
                elif q is not None and p is None and b.addr == q - len(run) + n:
                    pass
                else:
                    b.addr = -1
                b.notes.append("addr-inferred" if b.addr >= 0 else "addr-unknown")
            i = j


def merge(blocks: Iterable) -> Dict[int, object]:
    """Pick one block per physical address: first CRC-good copy wins (as the drive does);
    if no good copy exists keep the copy with the fewest GCR errors (for forensic output)."""
    blocks = list(blocks)
    infer_bad_addresses(blocks)
    best: Dict[int, object] = {}
    for b in blocks:
        if b.addr < 0:
            continue
        cur = best.get(b.addr)
        if cur is None:
            best[b.addr] = b
        elif not cur.crc_ok and (b.crc_ok or b.gcr_errors < cur.gcr_errors):
            best[b.addr] = b
    return best


def _make_ecc_block(addr, data, cb3, template):
    nb = replace(template, data=data, crc_ok=True, source="ecc", addr=addr, notes=list(template.notes) + ["ecc"])
    if cb3 is not None:
        ctl = bytes([cb3]) + template.ctl[1:]
        nb = replace(nb, ctl=ctl, btype=cb3 & 0x0F, filemark=(cb3 & 0x0F) == F.BT_FILEMARK)
    else:
        nb.notes.append("cb3-unknown")
    return nb


def apply_ecc(fmt: F.Fmt, by_addr: Dict[int, object], log=print) -> Optional[E.EccParams]:
    if not fmt.frame_data:
        return None
    params = E.calibrate(by_addr)
    if params is None:
        log("ECC: could not calibrate parameters (need >=1 complete CRC-good frame) - CRC-only mode")
        return None
    log(f"ECC: calibrated {params}")
    st = E.correct_frames(by_addr, params, _make_ecc_block)
    log(f"ECC: frames={st['frames']} corrected_blocks={st['corrected_blocks']} "
        f"uncorrectable_frames={st['uncorrectable_frames']}")
    return params


class _FixedStream:
    """Byte stream cut into fixed-size records, remembering which byte ranges are unreliable."""

    def __init__(self, size: int, items: List[Item]):
        self.size, self.items = size, items
        self.buf = bytearray()
        self.bad: List[List[int]] = []      # [start, end) offsets into buf

    def add(self, data: bytes, bad: bool = False):
        if bad:
            self.bad.append([len(self.buf), len(self.buf) + len(data)])
        self.buf += data
        self._emit(final=False)

    def _emit(self, final: bool):
        while len(self.buf) >= self.size or (final and self.buf):
            n = min(self.size, len(self.buf))
            isbad = any(s < n and e > 0 for s, e in self.bad)
            self.items.append(Item("record", bytes(self.buf[:n]), isbad))
            del self.buf[:n]
            self.bad = [[s - n, e - n] for s, e in self.bad if e - n > 0]

    def flush(self):
        self._emit(final=True)
        self.bad = []


def logical_525(by_addr: Dict[int, object], params: Optional[E.EccParams], fixed_record: int,
                var_count: str = "auto", log=print) -> List[Item]:
    items: List[Item] = []
    if not by_addr:
        return items
    lo, hi = min(by_addr), max(by_addr)
    ecc_slots = set()
    if params is not None:
        ecc_slots = {(params.phase + 14) % 16, (params.phase + 15) % 16}
    cur = bytearray()
    cur_bad = False
    cur_addrs: List[int] = []
    fixed = _FixedStream(fixed_record, items)
    mode = None                              # 'fixed' | 'var' - from the last good data block

    def flush_var():
        nonlocal cur, cur_bad, cur_addrs
        if cur or cur_addrs:
            items.append(Item("record", bytes(cur), cur_bad, cur_addrs))
        cur, cur_bad, cur_addrs = bytearray(), False, []

    # next / previous good (non-ECC) block type for every address, for context inference
    NONDATA = (F.BT_FILEMARK, F.BT_SETMARK, F.BT_FILLER, F.BT_EOR, F.BT_IDENT)
    addrs = [a for a in range(lo, hi + 1) if not (params is not None and (a % 16) in ecc_slots)]
    next_good, nt = {}, None
    for a in reversed(addrs):
        next_good[a] = nt
        b = by_addr.get(a)
        if b is not None and b.crc_ok:
            nt = b.btype
    prev_t = None

    var_loc = None
    for a in addrs:
        b = by_addr.get(a)
        if b is None or not b.crc_ok:
            if prev_t in NONDATA + (None,) and next_good[a] in (F.BT_FILLER, F.BT_EOR, None):
                log(f"addr {a}: {'missing' if b is None else 'CRC bad'} between {F.BT_NAMES.get(prev_t, prev_t)} "
                    f"and {F.BT_NAMES.get(next_good[a], 'end')} - assumed filler, skipped")
                continue
            # type unknown: follow the mode of the surrounding good blocks
            log(f"addr {a}: {'missing' if b is None else 'CRC bad'} - emitting as bad data ({mode or 'var'})")
            data = b.data if b is not None else bytes(1024)
            if mode == "fixed":
                fixed.add(data, bad=True)
            else:
                cur += data
                cur_bad = True
                cur_addrs.append(a)
            continue
        t = b.btype
        prev_t = t
        if t == F.BT_FULL_QIC02:
            mode = "fixed"
            fixed.add(b.data)
        elif t == F.BT_FULL_PARTIAL:
            mode = "var"
            cur += b.data
            cur_addrs.append(a)
        elif t == F.BT_FULL_END:
            mode = "var"
            cur += b.data
            cur_addrs.append(a)
            flush_var()
        elif t in (F.BT_VAR_0, F.BT_VAR_1, F.BT_VAR_2, F.BT_VAR_3):
            mode = "var"
            n, var_loc = _var_count(b, var_count, var_loc, log)
            cur += b.data[:n]
            cur_addrs.append(a)
            flush_var()
        elif t in (F.BT_FILEMARK, F.BT_SETMARK):
            fixed.flush()
            flush_var()
            items.append(Item("tapemark" if t == F.BT_FILEMARK else "setmark", addrs=[a]))
        elif t == F.BT_CANCEL:
            # cancels the filemark(s) left at the end of a previous recording session
            for i in range(len(items) - 1, -1, -1):
                if items[i].kind in ("tapemark", "setmark"):
                    log(f"addr {a}: cancel block removes {items[i].kind} at addr {items[i].addrs}")
                    items.pop(i)
                    break
                if items[i].kind == "record":
                    break
        elif t == F.BT_EOR:
            break
        elif t in (F.BT_FILLER, F.BT_IDENT):
            if t == F.BT_IDENT:
                log(f"addr {a}: identifier block: {b.data[:64]!r}")
            continue
        else:
            log(f"addr {a}: unknown block type {t:#x}, treated as data")
            cur += b.data
            cur_addrs.append(a)
    fixed.flush()
    flush_var()
    items.append(Item("eod"))
    return items


def _var_count(b, mode, locked, log):
    """Byte count of a variable (short) data block.

    Type 0100..0111 gives count bits 9..8 (ranges 1-255, 256-511, 512-767, 768-1023).  Where the
    low 8 bits live is NOT stated in the Tandberg manual.  'auto' tries plausible locations and locks
    onto the first that gives counts within the type's range.  Confirm with a test tape written in
    variable-block mode (see docs) and then pass --var-count explicitly.
    """
    hi = (b.btype & 3) << 8
    d = b.data
    cands = {
        "last": hi | d[1023],
        "first": hi | d[0],
        "last2be": ((d[1022] << 8) | d[1023]) & 0x3FF,
        "last2le": ((d[1023] << 8) | d[1022]) & 0x3FF,
    }
    rng = (max(1, hi), hi + 255)
    if mode != "auto":
        return cands[mode], mode
    if locked:
        return cands[locked], locked
    for k, v in cands.items():
        if rng[0] <= v <= rng[1]:
            log(f"variable block count location guessed as '{k}' (UNVERIFIED)")
            return v, k
    log("variable block count not determinable; emitting full 1024 bytes")
    return 1024, None


def logical_150(by_addr: Dict[int, object], fixed_record: int, log=print) -> List[Item]:
    items: List[Item] = []
    if not by_addr:
        return items
    lo, hi = min(by_addr), max(by_addr)
    fs = _FixedStream(fixed_record, items)
    for a in range(lo, hi + 1):
        b = by_addr.get(a)
        if b is not None and b.filemark:
            fs.flush()
            items.append(Item("tapemark", addrs=[a]))
            continue
        if b is None or not b.crc_ok:
            log(f"block {a}: {'missing' if b is None else 'CRC bad'} - emitting as bad data")
            fs.add(b.data if b is not None else bytes(512), bad=True)
            continue
        if b.btype == F.CN_NORMAL:
            fs.add(b.data)
        elif b.btype == F.CN_TD_ECC_CANCEL:
            for i in range(len(items) - 1, -1, -1):
                if items[i].kind == "tapemark":
                    items.pop(i)
                    break
                if items[i].kind == "record":
                    break
        # control / filler / map / vendor ECC blocks carry no user data
    fs.flush()
    items.append(Item("eod"))
    return items
