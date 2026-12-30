#!/usr/bin/env python3
"""Export a qicrecover project to a SIMH .tap image, without moving the tape.

Every capture the project recorded is decoded again (in the direction the track was written - passes that ran
the other way are left out unless --with-reverse), all blocks are merged by tape block number (the first
CRC-good copy wins; blocks that never read cleanly are tried by multi-pass repair), and the logical tape -
records and filemarks - is written out:

    PROJECT/export/tape.tap         SIMH image, 512-byte records, bad records flagged (SIMH error class)
    PROJECT/export/fileNNN.bin      the data of each tape file (between filemarks), for quick inspection
    PROJECT/export/report.txt       what was used, and every block that is still bad or missing

    python3 tools/export_project.py PROJECT [--passes 1,5,6] [--with-reverse] [--record-size 512|auto|N]
                                    [--also OTHER_PROJECT_OF_THE_SAME_CARTRIDGE ...] [--no-combine]

Other projects of the same cartridge in the same folder are found by themselves (their first 16 blocks match)
and their reads are pooled with this one's; blocks no read got right are then rebuilt from all the damaged
copies where the CRC allows it (the method of tools/repair_block.py).

Decoded captures are cached in PROJECT/export/cache, so running it again is quick. The app must be closed or
idle; nothing here touches the drive.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qicrecover.export import export_project  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--passes", help="comma-separated pass ids to use (default: all with a capture)")
    ap.add_argument("--with-reverse", action="store_true",
                    help="also use passes that ran against the track's recording direction")
    ap.add_argument("--record-size", default="512",
                    help="bytes per .tap record (default 512, the physical block). 'auto': each labelled data file "
                         "cut into its HDR2 block size - only right if every record of the file is that size; "
                         "variable-length tapes need their control blocks decoded (docs/RECOVERY_APP.md)")
    ap.add_argument("--also", action="append", default=None, metavar="PROJECT",
                    help="another project made from the SAME cartridge: its captures count as more reads "
                         "(default: every project in the same folder whose first blocks match is used)")
    ap.add_argument("--no-combine", action="store_true", help="use this project's own reads only")
    a = ap.parse_args()
    tty = sys.stderr.isatty()

    def progress(pid, f):
        if tty:
            print(f"\r  decoding pass {pid}: {f * 100:3.0f} %", end="" if f < 1 else "\n", file=sys.stderr,
                  flush=True)
    try:
        export_project(a.project, [int(x) for x in a.passes.split(",")] if a.passes else None, a.with_reverse,
                       a.record_size, log_fn=lambda s: print(s, flush=True), also=a.also,
                       auto_combine=not a.no_combine, progress=progress)
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
