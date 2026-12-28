"""Export a project to a SIMH .tap image from its stored captures (no tape motion). See tools/export_project.py."""
import json
import os
import pickle
import sqlite3

import numpy as np

from qicflux import formats as F
from qicflux.assemble import infer_bad_addresses, merge, logical_150
from qicflux.fluxio import open_flux
from qicflux.pipeline import decode_capture
from qicflux.simh import write_tap
from .drive import Cartridge
from .real import MAX_ADDR

RATE = 16e6


def apply_repairs(P, blocks, fmt, log=print):
    """Blocks rebuilt offline (export/repairs.json: {addr: {"payload": hex, "info": ...}}), as CRC-good copies.
    Each is checked against its CRC again here, and its header must name its own block number."""
    from dataclasses import replace
    from qicflux.blocks import BlockDecoder, crc_ok_payload
    path = os.path.join(P, "export", "repairs.json")
    if not os.path.exists(path):
        return []
    reps = json.load(open(path))
    out = []
    for k, r in reps.items():
        addr = int(k)
        tmpl = next((b for b in blocks if b.addr == addr), None)
        if tmpl is None:
            continue
        payload = bytes.fromhex(r["payload"])
        if not crc_ok_payload(fmt, payload, tmpl.crc_kx):
            log(f"repair of block {addr} does not pass its CRC - ignored")
            continue
        n = fmt.data_len
        nb = replace(tmpl, data=payload[:n], ctl=payload[n:n + fmt.ctl_len], payload=payload, crc_ok=True,
                     mask=bytes(len(payload)), gcr_errors=0, source="repair", alt=[],
                     crc_stored=int.from_bytes(payload[n + fmt.ctl_len:], "big"),
                     notes=list(tmpl.notes) + [r.get("info", "offline repair")])
        BlockDecoder(fmt)._parse(nb, False)
        if nb.addr != addr:
            log(f"repair of block {addr} names block {nb.addr} in its header - ignored")
            continue
        log(f"block {addr}: using offline repair ({r.get('info', '')})")
        out.append(nb)
    return out


def load_blocks(P, passes=None, with_reverse=False, also=(), log=print):
    """Every decoded block of the project's captures (and of `also` projects of the same cartridge), cleaned of
    wild block numbers. Decodes are cached in each project's export/cache. Returns (blocks, used, cart, fmt)."""
    meta = json.load(open(os.path.join(P, "project.json")))
    cart = Cartridge(**meta["cartridge"])
    fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150}[cart.format]
    out = os.path.join(P, "export")
    cache = os.path.join(out, "cache")
    os.makedirs(cache, exist_ok=True)
    db = sqlite3.connect(os.path.join(P, "blocks.sqlite"))
    rows = [(pid, kind, track, direction, cap, cache, "")
            for pid, kind, track, direction, cap in
            db.execute("select id, kind, track, direction, capture from passes order by id")]
    for Q in also:
        qc = os.path.join(Q, "export", "cache")
        os.makedirs(qc, exist_ok=True)
        qdb = sqlite3.connect(os.path.join(Q, "blocks.sqlite"))
        tag = os.path.basename(os.path.normpath(Q))
        rows += [(pid, kind, track, direction, cap, qc, tag) for pid, kind, track, direction, cap in
                 qdb.execute("select id, kind, track, direction, capture from passes order by id")]
    want = set(passes) if passes else None
    blocks, used = [], []
    for pid, kind, track, direction, cap, cdir, tag in rows:
        if want is not None and (tag or pid not in want):
            continue
        if tag:
            pid = f"{tag}:{pid}"
        if not cap or not os.path.exists(cap):
            log(f"pass {pid}: no capture file - skipped")
            continue
        rev = direction != cart.direction(track)
        if rev and not with_reverse:
            log(f"pass {pid} ({kind}, track {track} {direction}): against the recording direction - skipped")
            continue
        cf = os.path.join(cdir, f"pass{int(str(pid).split(':')[-1]):04d}.pkl")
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

    return blocks, used, cart, fmt


def export_project(P, passes=None, with_reverse=False, record_size=512, log_fn=print, also=()):
    """Decode the project's captures, merge, and write export/tape.tap, export/fileNNN.bin and
    export/report.txt. Returns a dict with the paths and counts. `also`: other project folders made from the
    SAME cartridge - their captures are added as more reads of each block (more copies for multi-pass repair).
    Blocks rebuilt by tools/repair_block.py (export/repairs.json) are used where no read was CRC-good."""
    meta = json.load(open(os.path.join(P, "project.json")))
    out = os.path.join(P, "export")
    log_lines = []

    def log(*x):
        s = " ".join(str(v) for v in x)
        log_fn(s)
        log_lines.append(s)

    blocks, used, cart, fmt = load_blocks(P, passes, with_reverse, also, log)
    blocks += apply_repairs(P, blocks, fmt, log)
    if not blocks:
        raise RuntimeError("nothing decoded - no usable captures in the project")
    by = merge(blocks, fmt, multipass=True, log=log)
    lo, hi = min(by), max(by)
    bad = [x for x in range(lo, hi + 1) if x not in by or not (by[x].crc_ok or by[x].filemark)]
    log(f"merged: tape blocks {lo}..{hi}, {len(by)} present, {len(bad)} bad or missing")
    items = logical_150(by, record_size, log=lambda *x: None)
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
    return {"tap": tap, "report": os.path.join(out, "report.txt"), "files": n, "blocks": len(by),
            "bad": len(bad), "bad_blocks": [(x, where(x), file_of(x)) for x in bad]}


