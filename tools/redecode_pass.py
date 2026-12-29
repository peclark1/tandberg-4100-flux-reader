#!/usr/bin/env python3
"""Decode a project's pass again from its capture file and replace that pass's readings (the app must be closed).

For decoder or filter fixes after the fact - 2026-12-27: blocks numbered 16,000 and up were dropped by the real
drive's old filter, so track 0 of a longer cartridge lost its last stretch. The flux was in the capture all
along; this recovers it without moving the tape. Counter values are kept for blocks that were already there.

    python3 tools/redecode_pass.py PROJECT                 # list the passes and their captures
    python3 tools/redecode_pass.py PROJECT PASS_ID [...]   # decode those passes again
    ... --headers PASS_ID        show what the block headers of that pass say (track field, number range);
                                 changes nothing
    ... --forget-track TRACK     delete every reading on TRACK and its numbering, so the app surveys it afresh
                                 (2026-12-27: track 1 read before the per-track numbering fix)
    ... --relearn-spacing PASS_ID  set the cartridge's counts per block from that survey pass's own blocks
                                 (2026-12-27: a resumed Setup put back the nominal spacing, so track 1 raised a
                                 false slip stop of 2.75%)
    ... --rebase TRACK           re-anchor TRACK's block numbering to where the previous track ended (its
                                 readings are renumbered; the map and plan are rebuilt on the next start)
    ... --end-of-data TRACK      record every track after TRACK as blank (the recording ends on TRACK), so the
                                 survey is complete without passes over empty tape
    ... --mark-surveyed TRACK    also record TRACK as surveyed and clear a slip stop raised by that pass's own
                                 check (2026-12-27: a false stop at the end of track 0 would otherwise make
                                 Retry read the whole track again)
"""
import json
import math
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.drive import Cartridge  # noqa: E402
from qicrecover.real import MAX_ADDR, index_blocks  # noqa: E402

RATE = 16e6


def decode(row, cart):
    from qicflux import formats as F
    from qicflux.fluxio import open_flux
    from qicflux.pipeline import decode_capture
    pid, kind, track, direction, cap, _ = row
    fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150, "QIC-525": F.QIC525}[cart.format]
    rev = direction != cart.direction(track)
    print(f"pass {pid}: decoding {cap} ({'reverse' if rev else 'forward'}) ...", flush=True)
    from qicrecover.export import capture_rate
    blocks = decode_capture(open_flux(cap, samplerate=capture_rate(cap, RATE), channel=0, edges="rising"), fmt,
                            capture=cap, reverse=rev, log=lambda *a: None)
    return [b for b in blocks if 0 <= b.addr < MAX_ADDR]


def main():
    args = sys.argv[1:]
    mark = None
    if "--mark-surveyed" in args:
        i = args.index("--mark-surveyed")
        mark = int(args[i + 1])
        del args[i:i + 2]
    opt = {}
    for flag in ("--headers", "--forget-track", "--relearn-spacing", "--end-of-data", "--rebase"):
        if flag in args:
            i = args.index(flag)
            opt[flag] = int(args[i + 1])
            del args[i:i + 2]
    sys.argv = [sys.argv[0]] + args
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    proj = sys.argv[1]
    meta = json.load(open(os.path.join(proj, "project.json")))
    cart = Cartridge(**meta["cartridge"])
    db = sqlite3.connect(os.path.join(proj, "blocks.sqlite"))
    passes = {r[0]: r for r in db.execute("select id, kind, track, direction, capture, note from passes order by id")}
    pj = os.path.join(proj, "project.json")
    base = {int(k): v for k, v in (meta.get("track_base") or {}).items()}
    top = {int(k): v for k, v in (meta.get("track_top") or {}).items()}
    if "--rebase" in opt:
        t = opt["--rebase"]
        tb, tt = meta.get("track_base") or {}, meta.get("track_top") or {}
        if str(t) not in tb or str(t - 1) not in tt:
            sys.exit(f"track {t}: no numbering recorded, or track {t - 1}'s end unknown")
        old_b = tb[str(t)]
        nums = sorted(a for (a,) in db.execute("select addr from readings where track = ? and ok = 1", (t,)))
        if len(nums) < 100:
            sys.exit(f"track {t}: too few good readings to re-anchor")
        # the dense start: the first number followed by 20 more within 40 (a lone stray block is skipped, and no
        # genuine block is)
        i0 = next((i for i in range(len(nums) - 20) if nums[i + 20] - nums[i] <= 40), 0)
        lowest = old_b + nums[i0]
        prev = tt[str(t - 1)]
        if abs((lowest - 1) - prev) > 64:
            sys.exit(f"track {t}: its blocks start at tape block {lowest}, not just after track {t - 1}'s last "
                     f"({prev}) - not re-anchored; paste this to Claude")
        new_b = min(lowest - 1, prev)          # a track starts right after the previous one (repeats excepted)
        d = old_b - new_b                      # per-track number = tape number - base
        with db:
            n = db.execute("update readings set addr = addr + ? where track = ?", (d, t)).rowcount
            gone = db.execute("delete from readings where track = ? and addr < 0", (t,)).rowcount
        if gone:
            print(f"track {t}: {gone} reading(s) that now fall before the track's start removed (stray blocks)")
        with db:
            pass
        tb[str(t)] = new_b
        meta["track_base"] = tb
        hi = db.execute("select max(addr) from readings where ok = 1").fetchone()[0]
        if hi is not None:
            meta["cartridge"]["blocks_per_track"] = int(hi) + 1
        meta["regions"], meta["plan"] = [], []
        json.dump(meta, open(pj, "w"), indent=1)
        print(f"track {t}: base {old_b} -> {new_b} (track {t - 1} ended at tape block {prev}); {n} readings "
              f"renumbered by {d:+d}; blocks per track now {meta['cartridge']['blocks_per_track']}")
        return
    if "--forget-track" in opt:
        t = opt["--forget-track"]
        with db:
            n = db.execute("delete from readings where track = ?", (t,)).rowcount
        meta["track_done"] = [x for x in meta.get("track_done", []) if x != t]
        for d in ("track_base", "track_top"):
            (meta.get(d) or {}).pop(str(t), None)
        meta["slip_lock"] = None
        meta["plan"] = []
        json.dump(meta, open(pj, "w"), indent=1)
        print(f"track {t}: {n} readings deleted; it will be surveyed again")
        return
    if "--relearn-spacing" in opt:
        import numpy as np
        pid = opt["--relearn-spacing"]
        rows = db.execute("select addr, counter from readings where pass_id = ? and ok = 1 and counter is not null",
                          (pid,)).fetchall()
        if len(rows) < 1000:
            sys.exit(f"pass {pid}: only {len(rows)} good blocks with a counter value - not enough")
        a, c = np.array(rows, dtype=float).T
        slope = abs(np.polyfit(a, c, 1)[0])
        old = meta["cartridge"]["counts_per_block"]
        if abs(slope / old - 1) > 0.08:
            sys.exit(f"pass {pid}: {slope:.4f} counts/block is more than 8% from {old} - not changed")
        meta["cartridge"]["counts_per_block"] = round(float(slope), 4)
        meta["spacing_learned"] = True
        json.dump(meta, open(pj, "w"), indent=1)
        print(f"counts per block: {old} -> {slope:.4f} (from {len(rows)} good blocks of pass {pid})")
        if mark is None:
            return
    if "--headers" in opt:
        from collections import Counter
        pid = opt["--headers"]
        blocks = decode(passes[pid], cart)
        good = [b for b in blocks if b.crc_ok]
        print(f"pass {pid}: {len(blocks)} blocks, {len(good)} CRC-good")
        print("  header track field (good blocks):", dict(Counter(b.track for b in good).most_common(6)))
        if good:
            a = sorted(b.addr for b in good)
            print(f"  block numbers (good): {a[0]} .. {a[-1]}, median {a[len(a) // 2]}")
            print("  first 10 in tape order:", [(b.track, b.addr) for b in good[:10]])
        bad = [b.addr for b in blocks if not b.crc_ok]
        print(f"  failed blocks: {len(bad)}, numbers over 100000: {sum(x > 100000 for x in bad)}")
        return
    if len(sys.argv) == 2 and mark is None:
        for pid, kind, track, direction, cap, note in passes.values():
            n, hi = db.execute("select count(*), max(addr) from readings where pass_id = ?", (pid,)).fetchone()
            here = "capture present" if cap and os.path.exists(cap) else "no capture"
            print(f"pass {pid:>3}  {kind:<9} track {track:>2} {direction:<8} {n:>6} readings, highest block "
                  f"{hi}  ({here})  {note or ''}")
        return
    for pid in map(int, sys.argv[2:]):
        _, kind, track, direction, cap, _ = passes[pid]
        if not cap or not os.path.exists(cap):
            print(f"pass {pid}: capture {cap} not found - skipped")
            continue
        old = {}
        cols = [r[1] for r in db.execute("pragma table_info(readings)")]
        ctr = "coalesce(counter, pos)" if "counter" in cols else "pos"
        for addr, c in db.execute(f"select addr, {ctr} from readings where pass_id = ?", (pid,)):
            if c is not None:
                old.setdefault(addr, c)
        n0 = db.execute("select count(*) from readings where pass_id = ?", (pid,)).fetchone()[0]
        blocks = decode(passes[pid], cart)
        blocks, note = index_blocks(blocks, track, base, top, from_start=(kind == "survey"
                                                                         and track not in base))
        if note:
            print(f"pass {pid}: {note}")
        rows = []
        for b in blocks:
            bad = [i for i, m in enumerate(b.mask) if m] if not b.crc_ok else []
            c = old.get(b.addr)
            rows.append((pid, track, b.addr, c, int(b.crc_ok), json.dumps(bad or ([] if b.crc_ok else list(range(16)))),
                         b.source, float(b.quality), int(b.violations), c))
        with db:
            db.execute("delete from readings where pass_id = ?", (pid,))
            db.executemany("insert into readings(pass_id, track, addr, pos, ok, bad, source, quality, missing, "
                           "counter) values(?,?,?,?,?,?,?,?,?,?)", rows)
            res = json.dumps({"readings": len(rows), "ok": sum(r[4] for r in rows)})
            db.execute("update passes set result = ? where id = ?", (res, pid))
        good = [r[2] for r in rows if r[4]]
        print(f"pass {pid}: {n0} readings before, {len(rows)} now ({len(good)} CRC-good, blocks "
              f"{min(good) if good else '-'}..{max(good) if good else '-'})")
    meta = json.load(open(pj))
    meta["track_base"] = {str(k): v for k, v in base.items()}
    meta["track_top"] = {str(k): v for k, v in top.items()}
    json.dump(meta, open(pj, "w"), indent=1)
    if "--end-of-data" in opt:
        e = opt["--end-of-data"]
        meta["track_blank"] = sorted(set(meta.get("track_blank", [])) | set(range(e + 1, cart.tracks)))
        json.dump(meta, open(pj, "w"), indent=1)
        print(f"tracks {e + 1}..{cart.tracks - 1} recorded as blank (end of the recording on track {e})")
    if mark is not None:
        meta["track_done"] = sorted(set(meta.get("track_done", [])) | {mark})
        was = meta.get("slip_lock")
        meta["slip_lock"] = None
        if meta.get("interrupted") == "survey":   # else the app keeps offering Retry for a finished survey
            meta["interrupted"] = None
        json.dump(meta, open(pj, "w"), indent=1)
        print(f"track {mark} recorded as surveyed" + (f"; slip stop cleared (was: {was})" if was else ""))
    print("done - start the app on this project; it rebuilds the map from the readings")


if __name__ == "__main__":
    main()
