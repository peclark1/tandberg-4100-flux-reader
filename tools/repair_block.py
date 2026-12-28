#!/usr/bin/env python3
"""Try harder to rebuild blocks that never read CRC-good, from every damaged copy of them (no tape motion).

The export's multi-pass repair only searches bytes that the copies flag or dispute, and fixes everything else
to the majority. When that finds nothing, a byte it trusted is wrong too. This tool:

  1. shows every copy of the block: which pass, how many bytes its GCR flagged, and where copies disagree;
  2. ranks every byte by how unsure the copies are about it (flagged values count, at a quarter vote);
  3. widens the search one candidate value at a time, most-unsure byte first, re-checking the CRC at each step.

A CRC-16 cannot tell a right guess from a lucky one beyond a few thousand combinations, so a result is only
accepted when exactly one combination passes and the expected number of false matches (combinations / 65,536)
is at most --max-fp (default 0.05, i.e. at most 3,276 combinations). The header bytes are known (track and block
number) and are fixed. An accepted block goes to PROJECT/export/repairs.json; the next export uses it (checking
its CRC again) and the report names it as an offline repair.

    python3 tools/repair_block.py PROJECT [--also OTHER_PROJECT ...] BLOCK [BLOCK ...]
"""
import argparse
import collections
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicflux.assemble import _advance_zero, _crc0  # noqa: E402
from qicflux.crc import _T16, _T32  # noqa: E402
from qicrecover.export import load_blocks  # noqa: E402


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
    # known header: B0 = track, B2 B3 = block number low 16 bits, B1 low nibble = bits 16..19 (type nibble kept)
    hb = n
    base[hb] = track & 0xFF
    base[hb + 1] = (base[hb + 1] & 0xF0) | ((addr >> 16) & 0x0F)
    base[hb + 2] = (addr >> 8) & 0xFF
    base[hb + 3] = addr & 0xFF
    fixed = {hb, hb + 2, hb + 3}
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("blocks", nargs="+", type=int, help="tape block numbers (as in the export report)")
    ap.add_argument("--also", action="append", default=[], metavar="PROJECT")
    ap.add_argument("--max-fp", type=float, default=0.05)
    a = ap.parse_args()
    log = lambda s: print(s, flush=True)                # noqa: E731
    blocks, used, cart, fmt = load_blocks(a.project, also=a.also, log=lambda s: None)
    meta = json.load(open(os.path.join(a.project, "project.json")))
    base = {int(k): v for k, v in (meta.get("track_base") or {}).items()}
    path = os.path.join(a.project, "export", "repairs.json")
    reps = json.load(open(path)) if os.path.exists(path) else {}
    for addr in a.blocks:
        if any(b.addr == addr and b.crc_ok for b in blocks):
            log(f"block {addr}: already has a CRC-good read - nothing to do")
            continue
        copies = [b for b in blocks if b.addr == addr and not b.crc_ok]
        track = max((t for t, v in base.items() if v < addr), default=0)
        r = repair(addr, copies, fmt, track, a.max_fp, log)
        if r:
            reps[str(addr)] = {"payload": r[0].hex(), "info": r[1]}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(reps, f, indent=1)
    log(f"{len(reps)} repaired block(s) in {path}; run the export again to use them")


if __name__ == "__main__":
    main()
