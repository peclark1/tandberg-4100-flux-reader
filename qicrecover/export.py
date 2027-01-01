"""Export a project to a SIMH .tap image from its stored captures (no tape motion). See tools/export_project.py."""
import collections
import json
import os
import pickle
import sqlite3

import numpy as np

from qicflux import formats as F
from qicflux.assemble import Item, has_var_records, infer_bad_addresses, logical_150, logical_var, merge, \
    var_control
from qicflux.fluxio import open_flux
from qicflux.pipeline import decode_capture
from qicflux.simh import write_tap
from .drive import Cartridge
from .real import MAX_ADDR

RATE = 16e6      # sample rate of captures made before the rate was recorded next to each capture


def capture_rate(cap, default=RATE):
    """Sample rate of a capture: from CAPTURE.rate (written by RealDrive.start_capture since 2026-12-28),
    else the default (all earlier captures were made at 16 MHz)."""
    try:
        return float(open(cap + ".rate").read().strip())
    except (OSError, ValueError):
        return default
FP_BLOCKS = range(1, 17)      # tape blocks whose contents identify a cartridge (the first file: VOL1, HDR1 ...)


def fingerprint(blocks):
    """Identity of a cartridge: a hash of the CRC-good contents of its first 16 tape blocks. Two projects with
    the same fingerprint are reads of the same tape (or of byte-identical copies), so their reads can be pooled."""
    import hashlib
    got = {}
    for b in blocks:
        if b.crc_ok and b.addr in FP_BLOCKS and b.addr not in got:
            got[b.addr] = b.data
    if len(got) < 12:
        return None
    h = hashlib.sha1()
    for a in sorted(got):
        h.update(a.to_bytes(4, "big") + bytes(got[a]))
    return h.hexdigest()[:16]


def _cached_fingerprint(Q):
    """A project's fingerprint: stored in its project.json, else from its export cache (no decoding here)."""
    try:
        meta = json.load(open(os.path.join(Q, "project.json")))
    except (OSError, ValueError):
        return None, None
    if meta.get("fingerprint"):
        return meta["fingerprint"], meta
    cache = os.path.join(Q, "export", "cache")
    if os.path.isdir(cache):
        for fn in sorted(os.listdir(cache)):
            try:
                with open(os.path.join(cache, fn), "rb") as f:
                    fp = fingerprint(pickle.load(f))
            except Exception:                           # noqa: BLE001
                continue
            if fp:
                return fp, meta
    return None, meta


def same_tape_projects(P, fp, fmt_name):
    """Other projects in the same folder whose fingerprint matches: other reads of this cartridge."""
    parent = os.path.dirname(os.path.normpath(P))
    out = []
    for name in sorted(os.listdir(parent)):
        Q = os.path.join(parent, name)
        if os.path.normpath(Q) == os.path.normpath(P) or not os.path.isfile(os.path.join(Q, "project.json")):
            continue
        qfp, meta = _cached_fingerprint(Q)
        if qfp == fp and meta and (meta.get("cartridge") or {}).get("format") == fmt_name:
            out.append(Q)
    return out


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
        if fmt.crc_len == 2 and nb.btype >= 0xA:
            log(f"repair of block {addr} gives a block type the format does not use ({nb.btype}) - ignored")
            continue
        log(f"block {addr}: using offline repair ({r.get('info', '')})")
        out.append(nb)
    return out


_found = {}


def find_capture(P, cap):
    """A capture whose recorded path no longer exists (the project folder was renamed or moved): the file of
    the same name inside the project folder."""
    if P not in _found:
        _found[P] = {}
        for root, _, names in os.walk(P):
            if os.sep + "export" in root[len(P):]:
                continue
            for n in names:
                _found[P].setdefault(n, os.path.join(root, n))
    return _found[P].get(os.path.basename(cap))


def load_blocks(P, passes=None, with_reverse=False, also=(), log=print, progress=None):
    """Every decoded block of the project's captures (and of `also` projects of the same cartridge), cleaned of
    wild block numbers. Decodes are cached in each project's export/cache. Returns (blocks, used, cart, fmt)."""
    meta = json.load(open(os.path.join(P, "project.json")))
    cart = Cartridge(**meta["cartridge"])
    fmt = {"QIC-120": F.QIC120, "QIC-150": F.QIC150}[cart.format]
    out = os.path.join(P, "export")
    cache = os.path.join(out, "cache")
    os.makedirs(cache, exist_ok=True)
    db = sqlite3.connect(os.path.join(P, "blocks.sqlite"))
    rows = [(pid, kind, track, direction, cap, cache, "", P)
            for pid, kind, track, direction, cap in
            db.execute("select id, kind, track, direction, capture from passes order by id")]
    for Q in also:
        qc = os.path.join(Q, "export", "cache")
        os.makedirs(qc, exist_ok=True)
        qdb = sqlite3.connect(os.path.join(Q, "blocks.sqlite"))
        tag = os.path.basename(os.path.normpath(Q))
        rows += [(pid, kind, track, direction, cap, qc, tag, Q) for pid, kind, track, direction, cap in
                 qdb.execute("select id, kind, track, direction, capture from passes order by id")]
    want = set(passes) if passes else None
    blocks, used = [], []
    for pid, kind, track, direction, cap, cdir, tag, home in rows:
        if want is not None and (tag or pid not in want):
            continue
        if tag:
            pid = f"{tag}:{pid}"
        if cap and not os.path.exists(cap):
            cap = find_capture(home, cap)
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
            bl = decode_capture(open_flux(cap, samplerate=capture_rate(cap), channel=0, edges="rising"), fmt,
                                capture=cap,
                                reverse=rev, log=lambda *x: None,
                                progress=(lambda f, pid=pid: progress(pid, f)) if progress else None)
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

    for b in blocks:                 # decodes cached before 2026-12-29: a damaged block's nibble said "filemark"
        if b.filemark and not b.crc_ok and "filemark-pattern" not in (b.notes or []):
            b.filemark = False
    return blocks, used, cart, fmt


LABEL_IDS = ("VOL", "HDR", "EOF", "EOV", "UHL", "UTL")


def _labels_in(data):
    """IBM standard labels (EBCDIC, 80 bytes) at the start of a tape file: one per 512-byte QIC block, or packed
    as 80-byte records."""
    offs = sorted(set(range(0, min(len(data), 1024), 80)) | set(range(0, min(len(data), 2048), 512)))
    return [data[i:i + 80].decode("cp037", "replace") for i in offs
            if data[i:i + 3].decode("cp037", "replace") in LABEL_IDS]


def label_sections(items):
    """Pair each labelled tape file's HDR1/HDR2 with its EOF/EOV labels. Returns, per section: name, file sequence,
    block length (HDR2/EOF2), the block count in the trailer (EOF1/EOV1), the indices of the data tape files
    between the header and the trailer, their total bytes, and whether it ends the volume (EOV)."""
    files, cur = [], []
    for it in items:
        if it.kind == "record":
            cur.append(it)
        elif it.kind in ("tapemark", "eod"):
            if cur or it.kind == "tapemark":
                files.append(cur)
            cur = []
    out, sec = [], None
    for i, recs in enumerate(files):
        labs = _labels_in(b"".join(r.data for r in recs[:4])) if recs else []
        kinds = {lb[:4] for lb in labs}
        if "HDR1" in kinds:
            h1 = next(lb for lb in labs if lb.startswith("HDR1"))
            h2 = next((lb for lb in labs if lb.startswith("HDR2")), "")
            sec = {"name": h1[4:21].strip(), "seq": h1[31:35], "block": int(h2[5:10]) if h2[5:10].isdigit() else
                   None, "data": [], "bytes": 0, "count": None, "eov": False}
            if "EOF1" not in kinds and "EOV1" not in kinds:
                continue
        if sec is None:
            continue
        if kinds & {"EOF1", "EOV1"}:
            t1 = next(lb for lb in labs if lb[:4] in ("EOF1", "EOV1"))
            t2 = next((lb for lb in labs if lb[:4] in ("EOF2", "EOV2")), "")
            sec["count"] = int(t1[54:60]) if t1[54:60].isdigit() else None
            if sec["block"] is None and t2[5:10].isdigit():
                sec["block"] = int(t2[5:10])
            sec["eov"] = t1.startswith("EOV")
            c = sec["count"]
            if sec["block"] is None and c and sec["bytes"] % c == 0 and (sec["bytes"] // c) % 512 == 0:
                sec["block"], sec["inferred"] = sec["bytes"] // c, True      # no HDR2: from an exact fit only
            out.append(sec)
            sec = None
        elif not labs:
            sec["data"].append(i)
            sec["bytes"] += sum(len(r.data) for r in recs)
    return out, files


def regroup(items, sections, size_of):
    """Records of the data files cut to the block length their labels give (size_of(section) -> bytes or None).
    QIC has only 512-byte blocks on the tape; the host's larger blocks are restored from the labels."""
    target = {}
    for sec in sections:
        n = size_of(sec)
        if n and n % 512 == 0 and n > 512:
            for i in sec["data"]:
                target[i] = n
    out, fi, pend = [], 0, []            # pend: 512-byte records waiting to be joined

    def flush(final):
        n = target.get(fi)
        while pend and (final or sum(len(r.data) for r in pend) >= n):
            take, size = [], 0
            while pend and size < n:
                take.append(pend.pop(0))
                size += len(take[-1].data)
            out.append(Item("record", b"".join(r.data for r in take), any(r.bad for r in take)))
    for it in items:
        if it.kind == "record" and fi in target:
            pend.append(it)
            flush(False)
            continue
        if it.kind != "record":
            flush(True)
            if it.kind == "tapemark":
                fi += 1
        out.append(it)
    return out


def export_project(P, passes=None, with_reverse=False, record_size="auto", log_fn=print, also=None,
                   auto_combine=True, auto_repair=True, progress=None):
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

    blocks, used, cart, fmt = load_blocks(P, passes, with_reverse, (), log, progress)
    fp = fingerprint(blocks)
    combined = list(also or [])
    if also is None and auto_combine and fp:
        combined = same_tape_projects(P, fp, cart.format)
        if combined:
            log("other reads of this cartridge (same first blocks): " +
                ", ".join(os.path.basename(q) for q in combined))
    for Q in combined:
        qb, qused, _, _ = load_blocks(Q, None, with_reverse, (), log=lambda *x: None, progress=progress)
        tag = os.path.basename(os.path.normpath(Q))
        qfp = fingerprint(qb)
        if fp and qfp and qfp != fp:
            log(f"{tag}: a different cartridge (its first blocks differ) - not combined")
            continue
        for b in qb:
            b.notes = [f"pass {tag}:{x[5:]}" if x.startswith("pass ") else x for x in b.notes]
        log(f"{tag}: {len(qused)} passes, {sum(b.crc_ok for b in qb):,} good blocks added as further reads")
        blocks += qb
        used += [f"{tag}:{u}" for u in qused]
    if fp and meta.get("fingerprint") != fp:
        meta["fingerprint"] = fp
        with open(os.path.join(P, "project.json"), "w") as f:
            json.dump(meta, f, indent=1)
    blocks += apply_repairs(P, blocks, fmt, log)
    if not blocks:
        raise RuntimeError("nothing decoded - no usable captures in the project")
    by = merge(blocks, fmt, multipass=True, log=log)
    repaired = []
    if auto_repair:
        from .repair import repair
        base_t = {int(k): v for k, v in (meta.get("track_base") or {}).items()}
        for a in sorted(by):
            if by[a].crc_ok or by[a].filemark:
                continue
            copies = [b for b in blocks if b.addr == a and not b.crc_ok]
            t = max((t for t, v in base_t.items() if v < a), default=0)
            r = repair(a, copies, fmt, t, 0.05, log=lambda *x: None)
            if r:
                from dataclasses import replace
                from qicflux.blocks import BlockDecoder
                payload, info = r
                n = fmt.data_len
                nb = replace(by[a], data=payload[:n], ctl=payload[n:n + fmt.ctl_len], payload=payload,
                             crc_ok=True, mask=bytes(len(payload)), gcr_errors=0, source="repair", alt=[],
                             crc_stored=int.from_bytes(payload[n + fmt.ctl_len:], "big"),
                             notes=list(by[a].notes) + [info])
                BlockDecoder(fmt)._parse(nb, False)
                if fmt.crc_len == 2 and nb.btype >= 0xA:
                    log(f"block {a}: rebuild gives a block type the format does not use ({nb.btype}) - not used")
                    continue
                types = collections.Counter(b.btype for b in copies)
                top = types.most_common(1)[0][0] if types else None
                if top is not None and nb.btype != top and fmt.crc_len == 2 and top >= 0xA and nb.btype in (0, 1):
                    # the damaged copies agree on a type the format never uses - the damage itself - and the
                    # CRC-consistent rebuild gives a real one (2026-12-31, 1989 SAVSYS vol 1: five blocks 15 -> 0)
                    log(f"block {a}: rebuild gives block type {nb.btype} where the damaged copies showed {top}, a "
                        "type the format does not use - accepted")
                elif types and nb.btype != top:
                    log(f"block {a}: rebuild changes the block type ({types.most_common(1)[0][0]} -> {nb.btype}) "
                        "- not used")
                    continue
                if nb.addr == a:
                    by[a] = nb
                    repaired.append((a, info))
                    log(f"block {a}: rebuilt from {len(copies)} damaged copies ({info})")
    lo, hi = min(by), max(by)
    bad = [x for x in range(lo, hi + 1) if x not in by or not (by[x].crc_ok or by[x].filemark)]
    log(f"merged: tape blocks {lo}..{hi}, {len(by)} present, {len(bad)} bad or missing")
    decisions, var = [], record_size == "auto" and has_var_records(by)
    if var:
        # the host wrote variable-length records: rebuild them from the drive's control blocks
        lens = {}                       # most common record length in each stretch between filemarks
        cur_f, seg = [], []
        for x in range(lo, hi + 2):
            b = by.get(x)
            if x > hi or (b is not None and b.filemark):
                common = collections.Counter(vc[0] for vc in cur_f).most_common(1)
                for y in seg:
                    lens[y] = common[0][0] if common else None
                cur_f, seg = [], []
                continue
            seg.append(x)
            vc = var_control(b)
            if vc:
                cur_f.append(vc)
        items, decisions = logical_var(by, log=lambda *x: None, guess_size=lambda x: lens.get(x))
        nrec = sum(1 for it in items if it.kind == "record")
        log(f"records: variable length, rebuilt from {sum(1 for b in by.values() if var_control(b)):,} control "
            f"blocks: {nrec:,} records, {sum(1 for it in items if it.kind == 'record' and it.bad):,} flagged bad, "
            f"{len(decisions)} place(s) where a control block could not be used (listed below)")
    else:
        items = logical_150(by, 512 if record_size == "auto" else int(record_size), log=lambda *x: None)
    sections, files_ = label_sections(items)
    checks = []
    for sec in sections:
        nrec = sum(len(files_[i]) for i in sec["data"])
        if var:
            ok = sec["count"] == nrec
            note = (f"{nrec:,} records - matches" if ok else f"{nrec:,} records - DIFFERS by {nrec - sec['count']:+,}"
                    if sec["count"] is not None else "no count in the trailer")
        else:
            exp = sec["count"] * sec["block"] if sec["count"] is not None and sec["block"] else None
            note = (f"{sec['bytes']:,} bytes, {nrec:,} records of 512" + (
                f"; at {sec['block']} bytes per record that would be {exp:,} bytes" if exp else ""))
        extra = (f"; {len(sec['data'])} tape files between its header and trailer (expected 1): extra tapemark(s) "
                 "inside the data" if len(sec["data"]) > 1 else "")
        checks.append(f"  file {sec['seq']} {sec['name']}: trailer {'EOV1' if sec['eov'] else 'EOF1'} count "
                      f"{sec['count']}; data {sec['bytes']:,} bytes; {note}{extra}")
    if checks:
        log("label check (records in each data file against the count in its trailer):")
        for c in checks:
            log(c)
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
                labels = _labels_in(bytes(cur))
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

    # per-block manifest: where every block of the image came from, so a genuine read can be told from a
    # reconstruction or a filled gap (blocks.csv), and the evidence for every tapemark (report)
    seen, good_n, fm_n, fm_good = (collections.Counter() for _ in range(4))
    for b in blocks:
        if b.addr is None or b.addr < 0:
            continue
        seen[b.addr] += 1
        good_n[b.addr] += bool(b.crc_ok)
        fm_n[b.addr] += bool(b.filemark)
        fm_good[b.addr] += bool(b.filemark and b.crc_ok)

    def status(x):
        b = by.get(x)
        if b is None:
            return "missing (zero-filled, flagged bad in the .tap)"
        if b.filemark:
            return "tapemark"
        vc = var_control(b)
        if vc:
            return f"control block: record {vc[1]}, {vc[0]} bytes"
        if not b.crc_ok:
            return "bad (best damaged read, flagged bad in the .tap)"
        return {"flux": "read", "dpll-retry": "read (tracking-PLL retry)", "multipass": "combined from damaged reads",
                "repair": "rebuilt from damaged reads", "ecc": "rebuilt by tape ECC"}.get(b.source, b.source)

    with open(os.path.join(out, "blocks.csv"), "w") as f:
        f.write("tape_block,track_block,file,status,reads,crc_good_reads,filemark_reads\n")
        for x in range(lo, hi + 1):
            f.write(f"{x},\"{where(x)}\",\"{file_of(x)}\",\"{status(x)}\",{seen[x]},{good_n[x]},{fm_n[x]}\n")
    marks = [it.addrs[0] for it in items if it.kind == "tapemark" and it.addrs]
    rebuilt = [x for x in range(lo, hi + 1) if x in by and by[x].crc_ok and by[x].source not in ("flux", "dpll-retry")
               and not by[x].filemark]

    with open(os.path.join(out, "report.txt"), "w") as f:
        f.write("\n".join(log_lines) + "\n\n")
        if var:
            f.write(f"record boundaries not taken from a readable control block ({len(decisions)}):\n")
            for d in decisions:
                f.write(f"  block {d['at']} ({file_of(d['at'])}): {d['what']}\n")
            f.write("\n")
        f.write(f"blocks rebuilt rather than read cleanly ({len(rebuilt)}):\n")
        for x in rebuilt:
            f.write(f"  {x}  ({where(x)}, {file_of(x)}) - {status(x)}\n")
        f.write(f"\ntapemarks ({len(marks)}) - reads that saw a filemark / of them CRC-good / all reads of that "
                "block number; the files either side:\n")
        for x in marks:
            before = next((lb[:21].strip() for k, a0, a1, size, labels in files if a1 == x - 1 for lb in labels[:1]),
                          "data")
            f.write(f"  {x}  ({where(x)}): {fm_n[x]}/{fm_good[x]}/{seen[x]}, after {file_of(x - 1)} [{before}], "
                    f"before {file_of(x + 1)}\n")
        f.write("\n")
        f.write(f"passes used: {used}\n")
        f.write(f"bad or missing tape blocks ({len(bad)}):\n")
        for x in bad:
            f.write(f"  {x}  ({where(x)}, {file_of(x)}) - {'missing' if x not in by else 'CRC bad'}\n")
        f.write("\nlabels:\n")
        for k, a0, a1, size, labels in files:
            for lb in labels:
                f.write(f"  file{k:03d}: {lb.rstrip()}\n")
    log(f"report: {os.path.join(out, 'report.txt')}; per-block manifest: {os.path.join(out, 'blocks.csv')}")
    return {"tap": tap, "report": os.path.join(out, "report.txt"), "files": n, "blocks": len(by),
            "bad": len(bad), "bad_blocks": [(x, where(x), file_of(x)) for x in bad],
            "combined": [os.path.basename(os.path.normpath(q)) for q in combined], "repaired": repaired,
            "fingerprint": fp}


