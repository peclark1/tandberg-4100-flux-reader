"""Widened offline rebuild of blocks that never read CRC-good (see tools/repair_block.py for the method)."""
import collections

import numpy as np

from qicflux.assemble import _advance_zero, _crc0
from qicflux.crc import _T16, _T32


def crc_hits(fmt, base, search, target):
    """Indices of combinations (one value per searched byte) whose CRC matches; CRC linearity, vectorised."""
    width = 8 * fmt.crc_len
    n_msg = fmt.data_len + fmt.ctl_len
    L = fmt.payload_bytes
    tbl = _T32 if width == 32 else _T16
    acc = np.array([_crc0(bytes(base[:n_msg]), width) ^ int.from_bytes(bytes(base[n_msg:L]), "big")],
                   dtype=np.uint64)
    shapes = []
    for j, vs in search:
        contrib = []
        for v in vs:
            d = v ^ base[j]
            if j < n_msg:
                c = _advance_zero(tbl[d], n_msg - 1 - j, width) if d else 0
            else:
                c = d << (8 * (L - 1 - j))
            contrib.append(c)
        acc = (acc[:, None] ^ np.array(contrib, dtype=np.uint64)[None, :]).ravel()
        shapes.append(len(vs))
    return np.nonzero(acc == np.uint64(target))[0], shapes


def repair(addr, copies, fmt, track, max_fp, log):
    L = fmt.payload_bytes
    n = fmt.data_len
    readings = []                                       # (payload, mask, label)
    for b in copies:
        src = next((x for x in b.notes if x.startswith("pass ")), "?")
        if b.payload and len(b.payload) == L:
            readings.append((b.payload, b.mask, f"{src} ({b.source})"))
        for p, m in b.alt:
            if len(p) == L:
                readings.append((p, m, f"{src} (PLL retry)"))
    if not readings:
        log(f"block {addr}: no aligned copies to work from")
        return None
    log(f"block {addr} (track {track}): {len(readings)} readings from {len(copies)} copies")
    for p, m, lab in readings:
        log(f"   {lab}: {sum(m)} bytes flagged by GCR")
    # votes per byte: clean values 1, flagged values 0.25
    votes = []
    for j in range(L):
        c = collections.Counter()
        for p, m, _ in readings:
            c[p[j]] += 0.25 if m[j] else 1.0
        votes.append(c)
    base = bytearray(c.most_common(1)[0][0] for c in votes)
    # known header: B0 = track, B1 = block type (high nibble) | block number bits 16..19, B2 B3 = number. The
    # type is taken from the copies' clean votes and held fixed: a search that may change it can turn a data
    # block into a control block that carries no data (2026-12-27: a rebuild that dropped one 512-byte record)
    hb = n
    tv = collections.Counter()
    for p, m, _ in readings:
        if not m[hb + 1]:
            tv[p[hb + 1] >> 4] += 1
    btype = tv.most_common(1)[0][0] if tv else 0
    base[hb] = track & 0xFF
    base[hb + 1] = (btype << 4) | ((addr >> 16) & 0x0F)
    base[hb + 2] = (addr >> 8) & 0xFF
    base[hb + 3] = addr & 0xFF
    fixed = {hb, hb + 1, hb + 2, hb + 3}
    # uncertainty: share of the vote not on the leading value
    unsure = []
    for j, c in enumerate(votes):
        if j in fixed:
            continue
        tot = sum(c.values())
        top = c.most_common(1)[0][1]
        u = 1.0 - top / tot
        if any(m[j] for _, m, _ in readings):
            u = max(u, 0.2)
        if u > 0:
            unsure.append((u, j))
    unsure.sort(reverse=True)
    dis = [j for u, j in unsure if u >= 0.2]
    log(f"   {len(dis)} bytes in dispute or flagged; first ones at payload offsets "
        f"{sorted(dis)[:12]}{' ...' if len(dis) > 12 else ''}")
    target = copies[0].crc_kx[0] ^ copies[0].crc_kx[1]
    budget = int(max_fp * (1 << (8 * fmt.crc_len)))
    # candidate lists: leading value first, then the others by vote; widen most-unsure byte first
    cand = {j: [v for v, _ in votes[j].most_common()] for _, j in unsure}
    for j in cand:
        if base[j] in cand[j]:
            cand[j].remove(base[j])
        cand[j].insert(0, base[j])
    width = {j: 1 for j in cand}
    order = [j for _, j in unsure]
    tried = 0
    while True:
        search = [(j, cand[j][:width[j]]) for j in order if width[j] > 1]
        combos = int(np.prod([len(v) for _, v in search])) if search else 1
        if combos > budget:
            break
        hits, shapes = crc_hits(fmt, base, search, target)
        tried = combos
        if len(hits) == 1:
            idx = np.unravel_index(int(hits[0]), shapes) if shapes else ()
            sol = bytearray(base)
            for (j, vs), ii in zip(search, idx):
                sol[j] = vs[int(ii)]
            fp = combos / float(1 << (8 * fmt.crc_len))
            changed = sum(1 for (j, vs), ii in zip(search, idx) if int(ii) != 0)
            info = (f"offline repair: {len(readings)} readings, {len(search)} bytes searched, {combos} "
                    f"combinations, expected false matches {fp:.3f}, {changed} byte(s) off the majority value")
            log(f"   FOUND a unique CRC-consistent block: {info}")
            return bytes(sol), info
        if len(hits) > 1:
            log(f"   {len(hits)} combinations pass the CRC at {combos} - ambiguous, stopping")
            return None
        # widen: the most unsure byte that still has an untried candidate
        nxt = next((j for j in order if width[j] < len(cand[j])), None)
        if nxt is None:
            break
        width[nxt] += 1
    log(f"   nothing passes the CRC within {tried} combinations (limit {budget} for false-match "
        f"odds {max_fp}): the true value of some byte is not among the values any copy read")
    return None
