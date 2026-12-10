#!/usr/bin/env python3
"""Verify (or fix) the CRC of a Tandberg TDC 4000-series microcode image (READ BUFFER ID 6 / WRITE BUFFER
download format: 131072 bytes + 4-byte CRC) and print its header fields.

CRC = CRC-32, polynomial 0x140A0445 (the QIC-525 block CRC), preset 0xFFFFFFFF, MSB-first, no final
inversion, over the first 131072 bytes; stored big-endian.  Verified on a TDC 4100 rev 07:08 image.

    python3 tools/fwcrc.py rb_id6.bin            # verify + header
    python3 tools/fwcrc.py patched.bin --fix     # recompute and write the trailer in place
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from qicflux.crc import crc32_qic  # noqa: E402

SIZE = 131072


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--fix", action="store_true")
    a = ap.parse_args()
    d = bytearray(open(a.image, "rb").read())
    if len(d) not in (SIZE, SIZE + 4):
        sys.exit(f"unexpected size {len(d)} (want {SIZE} or {SIZE + 4})")
    body = bytes(d[:SIZE])
    calc = crc32_qic(body)
    stored = int.from_bytes(d[SIZE:SIZE + 4], "big") if len(d) == SIZE + 4 else None
    h = body[:48]
    print(f"revision  {h[12:16].decode(errors='replace')!r}   version {h[32:33]!r}   product {h[36:40].decode(errors='replace')!r}")
    i = body.find(b"TANDBERG TDC")
    if i >= 0:
        print("id string ", body[i:i + 52].split(b"\0")[0].decode(errors="replace"))
    print(f"CRC calc  {calc:08X}   stored {stored:08X}" if stored is not None else f"CRC calc  {calc:08X}   (no trailer)")
    if stored == calc:
        print("OK - image CRC verifies")
    elif a.fix:
        d[SIZE:SIZE + 4] = calc.to_bytes(4, "big")
        open(a.image, "wb").write(bytes(d[:SIZE + 4]))
        print("trailer written")
    else:
        print("MISMATCH - do not download this image")
        sys.exit(1)


if __name__ == "__main__":
    main()
