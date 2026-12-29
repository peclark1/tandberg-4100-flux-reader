"""qicflux command line.

  qicflux run   CAPTURE [CAPTURE...] --format qic525 -o tape.tap   # decode + merge + ECC + .tap
  qicflux decode CAPTURE --format qic525 -o track03.blocks         # flux -> blocks (pickle + .jsonl)
  qicflux build  BLOCKS [BLOCKS...] --format qic525 -o tape.tap    # blocks -> .tap
  qicflux analyze CAPTURE --format qic525 [--png heat.png]          # speed / quality / heat map

Capture inputs: *.qfx (Teensy capturer), *.csv/*.txt (times in s), anything else = sigrok binary
(needs --samplerate; --channel N --unitsize 1|2 --edges both|rising).  Append ':rev' to a capture
path if that track was read in the direction opposite to recording (forced-read mode).
"""
from __future__ import annotations

import argparse
import os
import json
import pickle
import sys

import numpy as np

from . import formats as F
from .assemble import merge, apply_ecc, logical_525, logical_150
from .fluxio import open_flux
from .pipeline import decode_capture
from .simh import write_tap


def _flux_kw(a):
    kw = {"edges": a.edges, "channel": a.channel, "unitsize": a.unitsize}
    if a.samplerate:
        kw["samplerate"] = float(a.samplerate)
    return kw


def _decode_all(a, log):
    fmt = F.get(a.format)
    blocks = []
    for spec in a.captures:
        rev = spec.endswith(":rev")
        path = spec[:-4] if rev else spec
        if a.clocked:
            from .fluxio import read_sigrok_clocked
            from .pipeline import decode_clocked
            ck, dt = (int(x) for x in a.clocked.split(","))
            ch = read_sigrok_clocked(path, float(a.samplerate), ck, dt, a.unitsize, a.clock_edge,
                                     a.data_invert, a.data_nrzi)
            blocks += decode_clocked(ch, fmt, capture=path, log=log)
            continue
        chunks = open_flux(path, **_flux_kw(a))
        heat = (path + ".heat.csv") if getattr(a, "heat", False) else None
        tty = sys.stderr.isatty() and not getattr(a, "quiet", False)

        def progress(f, path=path):
            print(f"\r{os.path.basename(path)}: decoding {f * 100:3.0f} %", end="" if f < 1 else "\n",
                  file=sys.stderr, flush=True)
        blocks += decode_capture(chunks, fmt, capture=path, reverse=rev, heat_csv=heat,
                                 retry=not getattr(a, "no_retry", False), log=log,
                                 progress=progress if tty else None)
    return fmt, blocks


def _build(fmt, blocks, a, log):
    by = merge(blocks, fmt, multipass=not a.no_multipass, log=log)
    log(f"merged: {len(by)} unique addresses, {sum(b.crc_ok for b in by.values())} CRC-good before ECC")
    params = None
    if fmt.frame_data and not a.no_ecc:
        params = apply_ecc(fmt, by, log)
    if fmt.crc_len == 4:
        items = logical_525(by, params, a.record_size, a.var_count, log)
    else:
        items = logical_150(by, a.record_size, log)
    st = write_tap(a.output, items, mark_bad=not a.no_bad_flag)
    log(f"wrote {a.output}: {st}")
    if a.report:
        with open(a.report, "w") as f:
            for addr in sorted(by):
                f.write(json.dumps(by[addr].summary()) + "\n")
    return st


def main(argv=None):
    p = argparse.ArgumentParser(prog="qicflux", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, captures=True):
        if captures:
            sp.add_argument("captures", nargs="+")
        sp.add_argument("--format", default="qic525", help="qic24|qic120|qic150|qic525|qic1000")
        sp.add_argument("--samplerate", help="sigrok binary sample rate, e.g. 24e6")
        sp.add_argument("--channel", type=int, default=0)
        sp.add_argument("--unitsize", type=int, default=1)
        sp.add_argument("--edges", default="both", choices=["both", "rising", "falling"])
        sp.add_argument("--clocked", help="CLK,DATA channel numbers: decode the drive's own separated "
                        "bitstream (e.g. RCLK,RDTST) instead of raw flux")
        sp.add_argument("--clock-edge", default="rising", choices=["rising", "falling"])
        sp.add_argument("--data-invert", action="store_true")
        sp.add_argument("--data-nrzi", action="store_true", help="data line is an NRZ level, '1' = change")
        sp.add_argument("--no-retry", action="store_true", help="disable tracking-PLL retries of CRC-bad blocks")
        sp.add_argument("-q", "--quiet", action="store_true")

    def build_opts(sp):
        sp.add_argument("-o", "--output", required=True)
        sp.add_argument("--record-size", type=int, default=512,
                        help="logical record size for fixed-block data (QIC-02 type / QIC-150). Default 512")
        sp.add_argument("--var-count", default="auto", choices=["auto", "last", "first", "last2be", "last2le"])
        sp.add_argument("--no-ecc", action="store_true")
        sp.add_argument("--no-multipass", action="store_true", help="disable multi-pass vote + CRC repair")
        sp.add_argument("--no-bad-flag", action="store_true", help="do not set SIMH error class on bad records")
        sp.add_argument("--report", help="write per-block JSONL report")

    sp = sub.add_parser("run"); common(sp); build_opts(sp); sp.add_argument("--heat", action="store_true")
    sp = sub.add_parser("decode"); common(sp); sp.add_argument("-o", "--output", required=True)
    sp.add_argument("--heat", action="store_true")
    sp = sub.add_parser("build"); common(sp, captures=False); sp.add_argument("blockfiles", nargs="+"); build_opts(sp)
    sp = sub.add_parser("analyze"); common(sp); sp.add_argument("--png"); sp.add_argument("--window", type=float, default=0.25)

    a = p.parse_args(argv)
    log = (lambda *x: None) if a.quiet else (lambda *x: print(*x, file=sys.stderr))

    if a.cmd == "run":
        a.heat = a.heat
        fmt, blocks = _decode_all(a, log)
        _build(fmt, blocks, a, log)
    elif a.cmd == "decode":
        fmt, blocks = _decode_all(a, log)
        with open(a.output, "wb") as f:
            pickle.dump({"format": fmt.name, "blocks": blocks}, f)
        with open(a.output + ".jsonl", "w") as f:
            for b in blocks:
                f.write(json.dumps(b.summary()) + "\n")
        log(f"saved {len(blocks)} blocks to {a.output}")
    elif a.cmd == "build":
        blocks, fmt = [], F.get(a.format)
        for bf in a.blockfiles:
            with open(bf, "rb") as f:
                d = pickle.load(f)
            fmt = F.get(d["format"])
            blocks += d["blocks"]
        _build(fmt, blocks, a, log)
    elif a.cmd == "analyze":
        fmt = F.get(a.format)
        for spec in a.captures:
            heat = spec + ".heat.csv"
            decode_capture(open_flux(spec, **_flux_kw(a)), fmt, capture=spec, heat_csv=heat,
                           heat_window_s=a.window, log=log)
            log(f"heat map written to {heat}")
            if a.png:
                _plot(heat, a.png, fmt)


def _plot(csv_path, png, fmt):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    d = np.genfromtxt(csv_path, delimiter=",", names=True)
    fig, ax = plt.subplots(3, 1, figsize=(10, 7), sharex=True)
    ax[0].plot(d["t_s"], d["cell_ns"]); ax[0].set_ylabel("bit cell (ns)")
    ax[0].axhline(fmt.cell_s * 1e9, ls="--", lw=0.8)
    ax[1].plot(d["t_s"], d["phase_rms"]); ax[1].set_ylabel("phase RMS (cells)")
    ax[2].bar(d["t_s"], d["blocks"], width=0.2, label="blocks")
    ax[2].bar(d["t_s"], d["crc_ok"], width=0.2, label="CRC ok")
    ax[2].set_ylabel("blocks"); ax[2].set_xlabel("time (s)"); ax[2].legend()
    fig.tight_layout(); fig.savefig(png, dpi=110)


if __name__ == "__main__":
    main()
