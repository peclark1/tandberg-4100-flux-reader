"""Tape format constants, taken from the Tandberg SLR (TDC 4000) Series Reference Manual (Aug 97), chapter 3 and 6.

All formats use NRZI recording of 0,2 GCR code bits (4b/5b, 10 code bits per byte).
Code-bit rate = (data bpi * 10/8) * tape speed.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Fmt:
    name: str
    tracks: int
    data_bpi: int          # data bits per inch
    ips: float             # tape speed this drive uses when reading this format
    data_len: int          # data bytes per block
    ctl_len: int           # control field / block address bytes
    crc_len: int           # CRC bytes
    frame_data: int = 0    # data blocks per ECC frame (0 = no ECC frames)
    frame_ecc: int = 0     # ECC blocks per frame

    @property
    def code_bps(self) -> float:
        """Code bits per second at nominal speed."""
        return self.data_bpi * 10 / 8 * self.ips

    @property
    def cell_s(self) -> float:
        """Nominal bit-cell time (seconds) = 1T."""
        return 1.0 / self.code_bps

    @property
    def payload_bytes(self) -> int:
        return self.data_len + self.ctl_len + self.crc_len

    @property
    def payload_bits(self) -> int:
        return self.payload_bytes * 10


QIC24 = Fmt("QIC-24", 9, 8000, 96, 512, 4, 2)
QIC120 = Fmt("QIC-120", 15, 10000, 96, 512, 4, 2)
QIC150 = Fmt("QIC-150", 18, 10000, 96, 512, 4, 2)
QIC525 = Fmt("QIC-525", 26, 16000, 120, 1024, 4, 4, frame_data=14, frame_ecc=2)
# Present for completeness; the TDC 4100 hardware may not read these.
QIC1000 = Fmt("QIC-1000", 30, 36000, 80, 1024, 4, 4, frame_data=14, frame_ecc=2)

ALL = {f.name.lower().replace("-", ""): f for f in (QIC24, QIC120, QIC150, QIC525, QIC1000)}


def get(name: str) -> Fmt:
    key = name.lower().replace("-", "").replace("_", "")
    if key not in ALL:
        raise KeyError(f"unknown format {name!r}; choose from {', '.join(ALL)}")
    return ALL[key]


# --- QIC-525 control byte 3 block types (Table 6.3) ---
BT_FULL_END = 0x0          # full data block, end of variable host block
BT_FULL_PARTIAL = 0x1      # full data block, partial (continues) variable host block
BT_FULL_QIC02 = 0x2        # full data block, QIC-02 compatible (fixed 512-byte host blocks)
BT_VAR_0 = 0x4             # variable data block 1..255 bytes, end of host block
BT_VAR_1 = 0x5             # 256..511
BT_VAR_2 = 0x6             # 512..767
BT_VAR_3 = 0x7             # 768..1023
BT_FILEMARK = 0x8
BT_FILLER = 0x9
BT_IDENT = 0xA
BT_SETMARK = 0xC
BT_EOR = 0xE
BT_CANCEL = 0xF

BT_NAMES = {
    BT_FULL_END: "data-end", BT_FULL_PARTIAL: "data-cont", BT_FULL_QIC02: "data-fixed",
    BT_VAR_0: "var0", BT_VAR_1: "var1", BT_VAR_2: "var2", BT_VAR_3: "var3",
    BT_FILEMARK: "filemark", BT_FILLER: "filler", BT_IDENT: "ident", BT_SETMARK: "setmark",
    BT_EOR: "eor", BT_CANCEL: "cancel",
}

# --- QIC-24/120/150 block-address control nibble (Figure 6.9) ---
CN_NORMAL = 0x0            # normal data block or filemark block (filemark = special data pattern)
CN_CONTROL = 0x1
CN_QIC150_CONTROL = 0x2
CN_TD_ECC_CONTROL = 0x3    # Tandberg vendor unique ...
CN_TD_ECC_FILEMARK = 0x4
CN_TD_ECC_FILLER = 0x5
CN_TD_ECC_FILLER150 = 0x6
CN_TD_ECC_CORRECTION = 0x7
CN_TD_ECC_CANCEL = 0x8
CN_TD_MAP = 0x9
