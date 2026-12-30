"""Merge decoded blocks (from one or many captures), apply frame ECC, rebuild the logical tape.

Output is a list of logical items: ('record', bytes, flags) | ('tapemark',) | ('setmark',) | ('eod',)
which simh.py serialises to a SIMH .tap image.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional

from . import formats as F
from . import ecc as E
from .crc import _T16, _T32

import collections
import itertools
import numpy as np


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


def _crc0(msg: bytes, width: int) -> int:
    tbl = _T32 if width == 32 else _T16
    mask = (1 << width) - 1
    c = 0
    for b in msg:
        c = ((c << 8) & mask) ^ tbl[((c >> (width - 8)) ^ b) & 0xFF]
    return c


def _advance_zero(c: int, nbytes: int, width: int) -> int:
    tbl = _T32 if width == 32 else _T16
    mask = (1 << width) - 1
    for _ in range(nbytes):
        c = ((c << 8) & mask) ^ tbl[(c >> (width - 8)) & 0xFF]
    return c


def multipass_repair(fmt: F.Fmt, groups: Dict[int, list], max_fp: float = 0.05, max_combos: int = 4_000_000,
                     log=print) -> Dict[int, tuple]:
    """Rebuild blocks that never read CRC-good from several aligned readings (passes / captures / PLL retries).

    Per byte: values seen in GCR-valid readings, one vote per pass.  Bytes every pass agrees on are fixed;
    near-unanimous bytes trust the majority; disputed bytes keep all seen values; bytes on which no two passes
    agree (or that no pass read cleanly) are treated as unknown (all 256).  The combinations are searched with
    CRC linearity; a result is accepted only if exactly one combination satisfies the CRC and the expected
    number of false matches (combinations / 2^CRC bits) is <= max_fp.  Returns {addr: (payload, info)}."""
    width = 8 * fmt.crc_len
    n_msg = fmt.data_len + fmt.ctl_len
    L = fmt.payload_bytes
    out = {}
    for addr, copies in groups.items():
        passes = []
        for b in copies:
            rd = []
            if b.payload and sum(b.mask) <= 5:
                rd.append((b.payload, b.mask))
            rd += list(b.alt)
            if rd:
                passes.append(rd)
        if not passes:
            continue
        np_ = len(passes)
        kx = copies[0].crc_kx
        votes = []
        for j in range(L):
            c = collections.Counter()
            for rd in passes:
                for v in {p[j] for p, m in rd if not m[j]}:
                    c[v] += 1
            votes.append(c)
        base = bytearray(c.most_common(1)[0][0] if c else 0 for c in votes)
        search = []
        for j, c in enumerate(votes):
            if not c:
                search.append((j, list(range(256))))
            elif len(c) == 1:
                continue
            else:
                top, cnt = c.most_common(1)[0]
                if np_ >= 3 and cnt >= np_ - 1:
                    continue
                if np_ >= 3 and cnt <= 1:
                    search.append((j, list(range(256))))
                else:
                    search.append((j, [v for v, _ in c.most_common()]))
        combos = 1
        for _, vs in search:
            combos *= len(vs)
        fp = combos / float(1 << width)
        if combos > max_combos or fp > max_fp:
            log(f"addr {addr}: multipass search too wide ({combos} combinations, FP {fp:.3f}) - left bad")
            continue
        target = kx[0] ^ kx[1]
        acc = np.array([_crc0(bytes(base[:n_msg]), width) ^ int.from_bytes(base[n_msg:L], "big")], dtype=np.uint64)
        shapes = []
        for j, vs in search:
            contrib = []
            for v in vs:
                d = v ^ base[j]
                if j < n_msg:
                    c = _advance_zero((_T32 if width == 32 else _T16)[d], n_msg - 1 - j, width) if d else 0
                else:
                    c = d << (8 * (L - 1 - j))
                contrib.append(c)
            acc = (acc[:, None] ^ np.array(contrib, dtype=np.uint64)[None, :]).ravel()
            shapes.append(len(vs))
        hits = np.nonzero(acc == np.uint64(target))[0]
        if len(hits) != 1:
            log(f"addr {addr}: multipass found {len(hits)} CRC-consistent candidates in {combos} - left bad")
            continue
        idx = np.unravel_index(int(hits[0]), shapes) if shapes else ()
        sol = bytearray(base)
        for (j, vs), ii in zip(search, idx):
            sol[j] = vs[int(ii)]
        out[addr] = (bytes(sol), f"multipass: {np_} passes, {len(search)} searched bytes, {combos} combos, FP {fp:.3f}")
    return out


def merge(blocks: Iterable, fmt: F.Fmt = None, multipass: bool = True, log=print) -> Dict[int, object]:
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
    if fmt is not None and multipass:
        groups = {}
        for b in blocks:
            if b.addr >= 0 and not b.crc_ok and not best[b.addr].crc_ok:
                groups.setdefault(b.addr, []).append(b)
        if groups:
            fixed = multipass_repair(fmt, groups, log=log)
            for addr, (payload, info) in fixed.items():
                t = best[addr]
                n = fmt.data_len
                nb = replace(t, data=payload[:n], ctl=payload[n:n + fmt.ctl_len], crc_ok=True, source="multipass",
                             payload=payload, mask=bytes(len(payload)), gcr_errors=0,
                             crc_stored=int.from_bytes(payload[n + fmt.ctl_len:], "big"),
                             notes=list(t.notes) + [info])
                from .blocks import BlockDecoder
                BlockDecoder(fmt)._parse(nb, False)
                if nb.addr != addr or (fmt.crc_len == 2 and nb.btype >= 0xA):
                    log(f"addr {addr}: multipass result names block {nb.addr}, type {nb.btype} - not used")
                    continue
                best[addr] = nb
                log(f"addr {addr}: recovered by {info}")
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


# --- Tandberg variable-length records on QIC-120/150 (decoded 2026-12-29 from SAVSYS 1994 volume 2) ---------
# A drive writing variable blocks in QIC-120/150 format puts a control block (control nibble 1) before every
# logical record: data byte 0 = 01h, bytes 1-2 = record length (big-endian, 1..32768), bytes 3-5 = record
# sequence number (big-endian, consecutive from 1). The record follows in ceil(length / 512) normal data
# blocks, the last one padded with whatever was in the buffer. Standard QIC-120 control blocks (byte 0 = drive
# type 04h/09h/0Fh, byte 1 = type) are something else and carry no user data.
VAR_CTL_ID = 0x01


def var_control(b):
    """(length, sequence) if b is a CRC-good Tandberg variable-record control block, else None."""
    if b is None or not b.crc_ok or b.filemark or b.btype != F.CN_CONTROL or len(b.data) < 6:
        return None
    if b.data[0] != VAR_CTL_ID:
        return None
    n = (b.data[1] << 8) | b.data[2]
    if not 1 <= n <= 32768:
        return None
    return n, int.from_bytes(bytes(b.data[3:6]), "big")


def has_var_records(by_addr) -> bool:
    return sum(1 for b in by_addr.values() if var_control(b)) >= 2


def logical_var(by_addr: Dict[int, object], log=print, guess_size=None):
    """Rebuild the host's logical records from the control blocks. Returns (items, decisions): decisions is a
    list of dicts, one per place where the records could not be taken straight from a CRC-good control block
    (a damaged or missing control block), saying what was done. guess_size(addr) may give the record size to
    assume there (e.g. the file's HDR2 block length) when the gap fits it exactly."""
    items: List[Item] = []
    decisions = []
    if not by_addr:
        return items, decisions
    lo, hi = min(by_addr), max(by_addr)
    a, last_seq = lo, None

    def plain(b):          # a block that can only be user data (or unknown)
        return b is None or not b.crc_ok or (b.btype == F.CN_NORMAL and not b.filemark)

    while a <= hi:
        b = by_addr.get(a)
        if b is not None and b.filemark:
            items.append(Item("tapemark", addrs=[a]))
            a += 1
            continue
        vc = var_control(b)
        if vc:
            n, seq = vc
            k = -(-n // 512)
            blocks = [by_addr.get(a + 1 + i) for i in range(k)]
            after = by_addr.get(a + 1 + k)
            avc = var_control(after)
            confirmed = (after is not None and after.filemark) or (avc is not None and avc[1] == seq + 1) or \
                a + 1 + k > hi
            odd = [a + 1 + i for i, x in enumerate(blocks) if x is not None and x.crc_ok and not plain(x)]
            if odd and confirmed:
                # the next control block (or filemark) is exactly where this record's length says it ends: the
                # odd block is a data block whose type bits were misread or misrebuilt
                decisions.append({"at": a, "what": f"block(s) {odd} inside record {seq} carry another block "
                                  "type, but the next control block confirms the record's length - used as data, "
                                  "record flagged bad", "length": n, "seq": seq})
                data = b"".join(bytes(x.data) if x is not None else bytes(512) for x in blocks)[:n]
                items.append(Item("record", data, True, addrs=[a] + [a + 1 + i for i in range(k)]))
                if last_seq is not None and seq != last_seq + 1:
                    decisions.append({"at": a, "what": f"record sequence jumps from {last_seq} to {seq}",
                                      "seq": seq})
                last_seq = seq
                a += 1 + k
                continue
            if odd:
                decisions.append({"at": a, "what": "control block's record runs into a non-data block",
                                  "length": n, "seq": seq})
                k = next(i for i, x in enumerate(blocks) if x is not None and x.crc_ok and not plain(x))
                blocks = blocks[:k]
            data = b"".join(bytes(x.data) if x is not None else bytes(512) for x in blocks)[:n]
            bad = any(x is None or not x.crc_ok for x in blocks)
            items.append(Item("record", data, bad, addrs=[a] + [a + 1 + i for i in range(k)]))
            if last_seq is not None and seq != last_seq + 1:
                decisions.append({"at": a, "what": f"record sequence jumps from {last_seq} to {seq}",
                                  "seq": seq})
            last_seq = seq
            a += 1 + k
            continue
        if b is not None and b.crc_ok and b.btype != F.CN_NORMAL:
            a += 1                                      # other control / filler / map block: no user data
            continue
        # data with no good control block in front of it: a damaged or missing control block. Collect the
        # run up to the next good control block or filemark.
        run = []
        while a <= hi and plain(by_addr.get(a)) and not (by_addr.get(a) is not None and by_addr[a].filemark):
            run.append(a)
            a += 1
        nxt = by_addr.get(a)
        nvc = var_control(nxt)
        missing = (nvc[1] - last_seq - 1) if (nvc and last_seq is not None) else None
        size = guess_size(run[0]) if guess_size else None
        if missing and size and len(run) == missing * (1 + (-(-size // 512))):
            k = -(-size // 512)
            for r in range(missing):
                blk = run[r * (1 + k) + 1:(r + 1) * (1 + k)]
                data = b"".join(bytes(by_addr[x].data) if by_addr.get(x) is not None else bytes(512)
                                for x in blk)[:size]
                bad = any(by_addr.get(x) is None or not by_addr[x].crc_ok for x in blk)
                items.append(Item("record", data, True, addrs=[run[r * (1 + k)]] + blk))
            decisions.append({"at": run[0], "what": f"{missing} control block(s) unreadable; {len(run)} blocks fit "
                              f"{missing} record(s) of the file's block size {size} exactly - rebuilt as such, "
                              "flagged bad", "blocks": [run[0], run[-1]], "seq": [last_seq + 1, nvc[1] - 1]})
        else:
            for x in run:
                blk = by_addr.get(x)
                items.append(Item("record", bytes(blk.data) if blk is not None else bytes(512), True, addrs=[x]))
            decisions.append({"at": run[0], "what": f"{len(run)} block(s) with no readable control block; record "
                              "boundaries unknown - written as 512-byte records, flagged bad (the drive does the "
                              "same: it reads them as fixed blocks)", "blocks": [run[0], run[-1]],
                              "missing_records": missing})
        last_seq = nvc[1] - 1 if nvc else None          # the gap has been reported once
    items.append(Item("eod"))
    for d in decisions:
        log(f"records: block {d['at']}: {d['what']}")
    return items, decisions
