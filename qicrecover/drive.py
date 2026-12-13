"""Drive backend interface shared by the simulator and the real drive."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

FORWARD, REVERSE = "forward", "reverse"


@dataclass
class Cartridge:
    format: str                 # "QIC-120", "QIC-150", "QIC-525", ...
    tracks: int                 # 15, 18, 26 ...
    blocks_per_track: int       # estimate (used for the map until blocks are seen)
    track_length: int           # physical length in position counts (BOT..EOT)
    lead_in: int                # counts from BOT to the first block of a forward track
    counts_per_block: float     # ~2.7 on QIC-120 (measured)
    block_bytes: int = 512      # data bytes per block (1024 on QIC-525)

    def direction(self, track: int) -> str:
        return FORWARD if track % 2 == 0 else REVERSE

    def block_position(self, track: int, addr: int) -> float:
        """Physical position (counts) of the start of block `addr` on `track` (serpentine layout)."""
        if track % 2 == 0:
            return self.lead_in + addr * self.counts_per_block
        return self.track_length - self.lead_in - (addr + 1) * self.counts_per_block

    def to_dict(self):
        return self.__dict__.copy()


@dataclass
class Reading:
    """One reading of one block from one pass."""
    track: int
    addr: int                   # logical block address within the track (0..)
    position: float             # physical position (counts)
    ok: bool                    # CRC good
    bad_bytes: List[int] = field(default_factory=list)   # damaged byte offsets when not ok
    source: str = "flux"        # flux | dpll-retry
    quality: float = -1.0       # timing-quality score 0..100 (qicflux.quality); -1 = unknown
    counter: float = float("nan")   # tachometer counter when the head was over the block (slip check)
    missing_pulses: int = 0     # flux intervals > 3 cells in this reading (dropouts / weak signal)


class DriveError(RuntimeError):
    pass


class DriveBackend:
    """Primitive operations. The engine composes them and enforces the safety rules."""

    def open(self) -> dict: ...
    def close(self) -> None: ...
    def cartridge(self) -> Cartridge: ...
    def prime(self) -> None: ...
    def seek_track(self, track: int, offset: int = 0) -> None: ...   # offset: head steps off nominal
    def track(self) -> int: ...
    def position(self) -> float: ...
    def moving(self) -> Optional[str]: ...
    def start_capture(self, path: str) -> None: ...
    def capture_alive(self) -> bool: ...
    def stop_capture(self) -> str: ...
    def move(self, direction: str) -> None: ...
    def stop(self) -> None: ...
    def readings(self, capture: str) -> List[Reading]: ...
    def sleep(self, seconds: float) -> None: ...
    def now(self) -> float: ...

    def capabilities(self) -> dict:
        """What this backend can do beyond the basics. The engine and GUI only use what is listed."""
        return {"head_offset_steps": 0, "jog": False, "slow_jog": False, "slip_check": False}

    def jog(self, direction: str, seconds: float) -> None:
        """Short manual motion (e.g. to take up slack). Blocks until stopped."""
        raise DriveError("manual jog not supported by this backend")
