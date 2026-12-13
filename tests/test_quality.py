"""Timing-quality score: cleaner flux scores higher; a short dropout counts as missing pulses."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from qicflux import formats as F, synth as S                      # noqa: E402
from qicflux.fluxio import FluxChunk                                # noqa: E402
from qicflux.pipeline import decode_capture                         # noqa: E402
from qicflux.quality import score                                   # noqa: E402

TICK = 24e6


def blocks_for(jitter, drop_block=None, seed=7):
    rng = np.random.default_rng(seed)
    items = [("rec", np.random.default_rng(1).integers(0, 256, 512 * 20, dtype=np.uint8).tobytes())]
    bits = S.bits_150(items)
    t = S.bits_to_flux(bits, F.QIC150.cell_s, rng, jitter=jitter)
    if drop_block is not None:
        blk_s = (F.QIC150.payload_bits + 220) * F.QIC150.cell_s
        t = S.damage(t, (drop_block + 0.5) * blk_s, 6 * F.QIC150.cell_s, rng)
    ticks = np.rint(t * TICK).astype(np.int64)
    return decode_capture([FluxChunk(ticks, TICK, {})], F.QIC150, retry=False, log=lambda *a: None)


def test_score_function():
    assert score(0.0, 0) == 100.0
    assert score(0.25, 0) == 50.0
    assert score(0.25, 2) == 34.0
    assert score(0.6, 0) == 0.0


def test_less_jitter_scores_higher():
    clean = [b.quality for b in blocks_for(0.02) if b.crc_ok]
    noisy = [b.quality for b in blocks_for(0.07) if b.crc_ok]
    assert clean and noisy
    assert np.median(clean) > np.median(noisy) + 10
    assert all(b.violations == 0 for b in blocks_for(0.02))


def test_dropout_shows_as_missing_pulses():
    blks = blocks_for(0.02, drop_block=5)
    assert any(b.violations > 0 for b in blks)
