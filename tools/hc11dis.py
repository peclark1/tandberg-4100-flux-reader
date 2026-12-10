#!/usr/bin/env python3
"""Bank-aware 68HC11 disassembly helper for the TDC 4100 microcode image (needs: pip install capstone).

Memory map (TDC 4100 rev 07:08, from READ BUFFER register snapshot + reset code):
  $0000-$005F  68HC11F1 registers (INIT=$00)        $0800        drive-control ASIC I/O
  $0060-$03FF  internal RAM (stack top $0363)       $0E00-$0FFF  EEPROM (CONFIG=$0F): serial, calibration
  $1000-$1FFF  flash (banked)                        $2000-$3FFF  8 KB external RAM (general chip select)
  $4000-$FFFF  flash (banked)                        bank select: PD5 (PORTD bit 5) = flash A16
  Far call: LDX #target ; JMP $4C68  (bank 0: BSET $08,#$20 ; bank 1: BCLR $08,#$20)
  Vectors: $FFD6-$FFFF, identical in both banks; RESET -> $410C

    python3 tools/hc11dis.py rb_id6.bin 0 410C 60       # bank 0, address $410C, 60 instructions
    python3 tools/hc11dis.py rb_id6.bin 1 1E47 80       # bank 1 SCI receive handler
    python3 tools/hc11dis.py rb_id6.bin vectors
"""
import sys

import capstone as C

VEC = ["SCI", "SPI", "PAI edge", "PA overflow", "TOF", "TI4O5", "TOC4", "TOC3", "TOC2", "TOC1",
       "TIC3", "TIC2", "TIC1", "RTI", "IRQ", "XIRQ", "SWI", "illegal opcode", "COP fail", "clock monitor", "RESET"]


def main():
    img = open(sys.argv[1], "rb").read()
    if sys.argv[2] == "vectors":
        for b in (0, 1):
            print(f"bank {b}:")
            for i, n in enumerate(VEC):
                o = b * 0x10000 + 0xFFD6 + 2 * i
                print(f"  ${0xFFD6 + 2 * i:04X} {n:15s} -> ${int.from_bytes(img[o:o + 2], 'big'):04X}")
        return
    bank, addr = int(sys.argv[2]), int(sys.argv[3], 16)
    n = int(sys.argv[4]) if len(sys.argv) > 4 else 40
    md = C.Cs(C.CS_ARCH_M680X, C.CS_MODE_M680X_6811)
    off = bank * 0x10000 + addr
    for i, ins in enumerate(md.disasm(img[off:off + 4 * n + 16], addr)):
        print(f"{bank}:{ins.address:04X}  {ins.bytes.hex():10s} {ins.mnemonic} {ins.op_str}")
        if i + 1 >= n:
            break


if __name__ == "__main__":
    main()
