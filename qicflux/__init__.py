"""qicflux - raw flux capture decoding for QIC-24/120/150/525 tapes (Tandberg TDC 4100/4200 class drives).

Pipeline:
    flux transition times  ->  clock recovery (pll.py)  ->  code bitstream
    -> block sync + GCR 4b/5b decode + CRC (blocks.py)
    -> multi-capture merge + frame ECC (ecc.py, assemble.py)
    -> logical records / filemarks  ->  SIMH .tap (simh.py)
"""
__version__ = "0.1.0"
