"""SIMH magnetic tape image (.tap) writer/reader.

Record:   <u32 LE length> <data> [pad byte if odd] <u32 LE length>
Tapemark: u32 0x00000000
End of medium: u32 0xFFFFFFFF
Bad-data record: the length words carry class 8 (0x80000000 | length) - SIMH reports a data error.
"""
from __future__ import annotations

import struct
from typing import Iterable, List, Tuple

MTR_ERF = 0x80000000
TMK = 0x00000000
EOM = 0xFFFFFFFF


def write_tap(path: str, items: Iterable, mark_bad: bool = True, setmark_as_tapemark: bool = True) -> dict:
    st = {"records": 0, "bad_records": 0, "tapemarks": 0, "bytes": 0}
    with open(path, "wb") as f:
        for it in items:
            if it.kind == "record":
                n = len(it.data)
                if n == 0:
                    continue
                hdr = n | (MTR_ERF if (it.bad and mark_bad) else 0)
                f.write(struct.pack("<I", hdr))
                f.write(it.data)
                if n & 1:
                    f.write(b"\x00")
                f.write(struct.pack("<I", hdr))
                st["records"] += 1
                st["bytes"] += n
                st["bad_records"] += int(it.bad)
            elif it.kind == "tapemark" or (it.kind == "setmark" and setmark_as_tapemark):
                f.write(struct.pack("<I", TMK))
                st["tapemarks"] += 1
            elif it.kind == "eod":
                f.write(struct.pack("<I", EOM))
    return st


def read_tap(path: str) -> List[Tuple[str, bytes, bool]]:
    out = []
    with open(path, "rb") as f:
        while True:
            h = f.read(4)
            if len(h) < 4:
                break
            (v,) = struct.unpack("<I", h)
            if v == TMK:
                out.append(("tapemark", b"", False))
                continue
            if v == EOM:
                out.append(("eom", b"", False))
                break
            n = v & 0x0FFFFFFF
            data = f.read(n)
            if n & 1:
                f.read(1)
            f.read(4)
            out.append(("record", data, bool(v & MTR_ERF)))
    return out
