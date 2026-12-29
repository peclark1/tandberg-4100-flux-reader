"""Condition monitor: is the tape (or the head) getting worse while we work on it?

Every block that read cleanly carries a timing-quality score (qicflux.quality). When a pass reads blocks that
were read cleanly before, the scores can be compared block for block: the same blocks, the same drive, the
same head offset. A pass whose blocks score clearly lower than they did before means something changed since:
oxide on the head, or tape that is starting to shed.

Where the drop is tells the two apart, as far as anything here can:
  * lower all along the pass: the head first (clean it and look at the swab); if a clean head does not bring
    it back, the whole tape is wearing.
  * lower only in part of the pass: that stretch of tape.

The survey has no earlier reads of the same blocks, so there each track is compared with the first tracks
surveyed in the same direction instead (the two directions score differently on some drives).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple


@dataclass
class Limits:
    min_blocks: int = 40          # fewer blocks compared than this: no verdict
    drop_points: float = 4.0      # a median drop must be at least this many points...
    drop_frac: float = 0.20       # ...and at least this fraction of the earlier median
    segments: int = 6             # the pass is cut into this many stretches to see where the drop is
    min_per_segment: int = 25     # blocks per stretch at least (a median of fewer is too noisy)


def median(v: Sequence[float]) -> float:
    s = sorted(v)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _dropped(before: float, now: float, lim: Limits) -> bool:
    return before - now >= max(lim.drop_points, lim.drop_frac * before)


def compare(samples: List[Tuple[float, int, float, float]], lim: Limits = Limits()) -> Optional[dict]:
    """samples: (position, block, quality before, quality now) for every block of one pass that read cleanly
    now and before. Returns None when there are too few to judge, else a dict with 'warn' and the numbers."""
    if len(samples) < lim.min_blocks:
        return None
    before = median([s[2] for s in samples])
    now = median([s[3] for s in samples])
    out = {"n": len(samples), "before": round(before, 1), "now": round(now, 1), "warn": False,
           "spread": None, "likely": None, "blocks": None}
    ordered = sorted(samples)
    k = max(1, min(lim.segments, len(ordered) // lim.min_per_segment))
    segs = [ordered[i * len(ordered) // k:(i + 1) * len(ordered) // k] for i in range(k)]
    hit = [seg for seg in segs if _dropped(median([s[2] for s in seg]), median([s[3] for s in seg]), lim)]
    out["segments"] = [k, len(hit)]
    everywhere = _dropped(before, now, lim)
    if not everywhere and not hit:
        return out
    out["warn"] = True
    if everywhere and (k < 3 or len(hit) * 3 >= 2 * k):
        out["spread"], out["likely"] = "everywhere", "head"
    else:
        part = [s for seg in hit for s in seg]
        out["spread"], out["likely"] = "local", "tape"
        out["blocks"] = [min(s[1] for s in part), max(s[1] for s in part)]
        out["before"] = round(median([s[2] for s in part]), 1)
        out["now"] = round(median([s[3] for s in part]), 1)
    return out


def compare_tracks(track_q: float, reference: List[float], lim: Limits = Limits()) -> Optional[dict]:
    """Survey: this track's median quality against the first tracks surveyed in the same direction."""
    if not reference:
        return None
    ref = median(reference)
    return {"before": round(ref, 1), "now": round(track_q, 1), "warn": _dropped(ref, track_q, lim),
            "spread": "everywhere", "likely": "head", "blocks": None}


def advice(c: dict, track: int, since: str) -> str:
    """One paragraph for the operator."""
    head = (f"Timing quality on track {track} fell from {c['before']:.0f} to {c['now']:.0f} compared with "
            f"{since}")
    if c.get("likely") == "tape" and c.get("blocks"):
        a, b = c["blocks"]
        return (head + f", but only around blocks {a:,}-{b:,}: that stretch of tape is probably getting worse "
                "(shedding, or a crease). Look at the brake band and the head for oxide before reading there "
                "again, and consider whether it is worth more passes.")
    return (head + " all along the pass. Check the head first: oxide on it lowers every block. Clean it and look "
            "at the swab, and look at the brake band; if a clean head does not bring the quality back, the tape "
            "itself is wearing.")
