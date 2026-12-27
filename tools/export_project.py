#!/usr/bin/env python3
"""Export a qicrecover project to a SIMH .tap image, without moving the tape.

Every capture the project recorded is decoded again (in the direction the track was written - passes that ran
the other way are left out unless --with-reverse), all blocks are merged by tape block number (the first
CRC-good copy wins; blocks that never read cleanly are tried by multi-pass repair), and the logical tape -
records and filemarks - is written out:

    PROJECT/export/tape.tap         SIMH image, 512-byte records, bad records flagged (SIMH error class)
    PROJECT/export/fileNNN.bin      the data of each tape file (between filemarks), for quick inspection
    PROJECT/export/report.txt       what was used, and every block that is still bad or missing

    python3 tools/export_project.py PROJECT [--passes 1,5,6] [--with-reverse] [--record-size 512]

Decoded captures are cached in PROJECT/export/cache, so running it again is quick. The app must be closed or
idle; nothing here touches the drive.
"""
import argparse
import json
import os
import pickle
import sqlite3
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicflux import formats as F  # noqa: E402
from qicflux.assemble import infer_bad_addresses, merge, logical_150  # noqa: E402
from qicflux.fluxio import open_flux  # noqa: E402
from qicflux.pipeline import decode_capture  # noqa: E402
from qicflux.simh import write_tap  # noqa: E402
from qicrecover.drive import Cartridge  # noqa: E402
from qicrecover.real import MAX_ADDR  # noqa: E402

RATE = 16e6


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--passes", help="comma-separated pass ids to use (default: all with a capture)")
    ap.add_argument("--with-reverse", action="store_true",
                    help="also use passes that ran against the track's recording direction")
    ap.add_argument("--record-size", type=int, default=512)
    a = ap.parse_args()
    P = a.project
    meta = json.load(open(os.path.join(P, "project.json")))
    cart = Cartridge(**meta["cartridge"])
    fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150}[cart.format]
    out = os.path.join(P, "export")
    cache = os.path.join(out, "cache")
    os.makedirs(cache, exist_ok=True)
    db = sqlite3.connect(os.path.join(P, "blocks.sqlite"))
    rows = db.execute("select id, kind, track, direction, capture from passes order by id").fetchall()
    want = {int(x) for x in a.passes.split(",")} if a.passes else None
    log_lines = []

    def log(*x):
        s = " ".join(str(v) for v in x)
        print(s, flush=True)
        log_lines.append(s)

    blocks, used = [], []
    for pid, kind, track, direction, cap in rows:
        if want is not None and pid not in want:
            continue
        if not cap or not os.path.exists(cap):
            log(f"pass {pid}: no capture file - skipped")
            continue
        rev = direction != cart.direction(track)
        if rev and not a.with_reverse:
            log(f"pass {pid} ({kind}, track {track} {direction}): against the recording direction - skipped")
            continue
        cf = os.path.join(cache, f"pass{pid:04d}.pkl")
        if os.path.exists(cf) and os.path.getmtime(cf) >= os.path.getmtime(cap):
            with open(cf, "rb") as f:
                bl = pickle.load(f)
        else:
            log(f"pass {pid} ({kind}, track {track} {direction}): decoding {os.path.basename(cap)} ...")
            bl = decode_capture(open_flux(cap, samplerate=RATE, channel=0, edges="rising"), fmt, capture=cap,
                                reverse=rev, log=lambda *x: None)
            with open(cf, "wb") as f:
                pickle.dump(bl, f)
        bl = [b for b in bl if 0 <= b.addr < MAX_ADDR]
        for b in bl:
            b.notes.append(f"pass {pid} track {track}")
        # A CRC-16 passes on random junk once in 65,536 tries, so a "good" block can still carry a wild number
        # (2026-12-27: tape block 976,373 on track 1 turned 49,000 blocks into a 500 MB image). Good blocks must
        # name this pass's track in their header (B0) - unless most of them don't (then B0 is not a track number
        # on this tape) - and lie inside the pass's dense range of good numbers.
        ok = [b for b in bl if b.crc_ok]
        if ok and sum(b.track == track for b in ok) * 2 >= len(ok):
            stray = [b for b in ok if b.track != track]
            bl = [b for b in bl if not (b.crc_ok and b.track != track)]
            if stray:
                log(f"pass {pid}: {len(stray)} good block(s) naming another track left out")
        nums = np.sort([b.addr for b in bl if b.crc_ok])
        if len(nums) > 100:
            lo_ok, hi_ok = nums[int(len(nums) * 0.001)] - 64, nums[int(len(nums) * 0.999)] + 64
            wild = [b for b in bl if b.crc_ok and not lo_ok <= b.addr <= hi_ok]
            if wild:
                log(f"pass {pid}: {len(wild)} good block(s) with numbers far outside the track left out: "
                    f"{sorted(b.addr for b in wild)[:5]}")
            bl = [b for b in bl if not (b.crc_ok and not lo_ok <= b.addr <= hi_ok)]
        infer_bad_addresses(bl)
        good = [b.addr for b in bl if b.crc_ok]
        if good:
            lo, hi = min(good), max(good)
            # a failed block's number is unchecked: keep it only inside this pass's range of good numbers
            # (a filemark's data pattern is not valid GCR, so it may not pass its CRC: allow it just past the end)
            bl = [b for b in bl if b.crc_ok or lo <= b.addr <= hi or (b.filemark and hi < b.addr <= hi + 16)]
        n_ok = sum(b.crc_ok for b in bl)
        log(f"pass {pid}: {len(bl)} blocks, {n_ok} CRC-good" + (f", tape blocks {lo}..{hi}" if good else ""))
        blocks += bl
        used.append(pid)

    if not blocks:
        sys.exit("nothing decoded")
    by = merge(blocks, fmt, multipass=True, log=log)
    lo, hi = min(by), max(by)
    bad = [x for x in range(lo, hi + 1) if x not in by or not (by[x].crc_ok or by[x].filemark)]
    log(f"merged: tape blocks {lo}..{hi}, {len(by)} present, {len(bad)} bad or missing")
    items = logical_150(by, a.record_size, log=lambda *x: None)
    tap = os.path.join(out, "tape.tap")
    st = write_tap(tap, items, mark_bad=True)
    log(f"wrote {tap}: {st}")

    # one plain file per tape file, for a quick look with file/hexdump; IBM standard labels (EBCDIC VOL1, HDR1,
    # EOF1 ...) are decoded so the report can say which saved object each bad block belongs to
    n, cur, first, files = 0, bytearray(), lo, []
    for it in items:
        if it.kind == "record":
            cur += it.data
        elif it.kind in ("tapemark", "eod"):
            if cur or it.kind == "tapemark":
                fn = os.path.join(out, f"file{n:03d}.bin")
                with open(fn, "wb") as f:
                    f.write(cur)
                end = it.addrs[0] - 1 if it.kind == "tapemark" and it.addrs else hi
                labels = [cur[i:i + 80].decode("cp037", "replace") for i in range(0, min(len(cur), 1024), 80)
                          if cur[i:i + 3].decode("cp037", "replace") in ("VOL", "HDR", "EOF", "EOV", "UHL", "UTL")]
                files.append((n, first, end, len(cur), labels))
                log(f"{os.path.basename(fn)}: {len(cur):,} bytes" +
                    (f"  {labels[0][:4]} {labels[0][4:21].strip()}" if labels else ""))
                n += 1
            cur = bytearray()
            if it.kind == "tapemark" and it.addrs:
                first = it.addrs[0] + 1

    def file_of(x):
        for i, (k, a0, a1, size, labels) in enumerate(files):
            if a0 is not None and a0 <= x <= a1:
                name = next((lb[4:21].strip() for f2 in reversed(files[:i]) for lb in f2[4]
                             if lb.startswith("HDR1")), "")
                return f"file{k:03d}" + (f", object {name}" if name else "")
        return "?"

    base = {int(k): v for k, v in (meta.get("track_base") or {}).items()}

    def where(x):
        t = max((t for t, b in base.items() if b < x), default=0)
        return f"track {t} block {x - base.get(t, 0)}"

    with open(os.path.join(out, "report.txt"), "w") as f:
        f.write("\n".join(log_lines) + "\n\n")
        f.write(f"passes used: {used}\n")
        f.write(f"bad or missing tape blocks ({len(bad)}):\n")
        for x in bad:
            f.write(f"  {x}  ({where(x)}, {file_of(x)}) - {'missing' if x not in by else 'CRC bad'}\n")
        f.write("\nlabels:\n")
        for k, a0, a1, size, labels in files:
            for lb in labels:
                f.write(f"  file{k:03d}: {lb.rstrip()}\n")
    log(f"report: {os.path.join(out, 'report.txt')}")


if __name__ == "__main__":
    main()
