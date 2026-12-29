# Tape read results

One section per cartridge: what it is, every recovery run (project, drive, passes) and the result, newest last.
The images and captures themselves stay on the capture host (`~/qic-projects/<project>/`); this file is the
record of what each run produced, so results can be compared across runs and drives.

**Adding a run.** After an export, copy the counts from `<project>/export/report.txt` (blocks, bad, records,
tapemarks, bytes) and the bad block list. To compare two runs of the same cartridge block by block:
`tools/compare_projects.py RUN_A RUN_B` (good on both and identical / only one good / bad on both / different).
An export pools every project of the same cartridge by default (same first blocks); `--no-combine` gives a
run's own result.

Drives: **4100** = Tandberg TDC 4100, firmware 07:08 (SN 41413055). **SLR5** = Tandberg SLR5 4.0/8.0GB, firmware
09:38 (SN 50377453). Both captured through the rear header (pin 5 RPLSTST) with the FX2 analyzer at 16 MHz.

---

## COBOL-400 1 OF 1 R02M00 — volume G0182

IBM OS/400 distribution, volume label `G0182` (November 1989; COBOL/400 parts dated August 1989). QIC-120,
15 tracks; data on tracks 0–2 (track 3 blank), blocks spaced +2.6–2.7 % from the nominal layout (written by
another drive). Write-protected throughout.

Content: 138 tapemarks, IBM standard labels (EBCDIC), 46 labelled files: `Q5728CB1.D00/D01/E00/E01`, then
`A00`–`A02` for each of P5728999, SS1, CM1, WP1, DS1, PC1, PW1, RG1, CB1, BA1, PL1, PS1, PT1 and DB1.

| Date | Project | Drive | Passes | Tape blocks | Bad | Notes |
|---|---|---|---|---|---|---|
| 2026-12-27 | `COBOL-400 1 OF 1 R02M00` | 4100 | 0 | — | — | first attempt, nothing kept |
| 2026-12-27 | `COBOL-400 1 OF 1 R02M00 TRY2` | 4100 | 31 | 49,062 | 7 | 13669, 19644, 21340, 23738 (missing), 25743, 34342 (missing), 48786 |
| 2026-12-27 | `COBOL-400 1 OF 2 R02M00 TRY 3` | 4100 | 30 | 49,062 | 3 (export pooled with TRY2) | 13669, 19644, 25743; same cartridge despite the "1 OF 2" in the name (pooled by its first blocks) |
| 2026-12-27 | `COBOL-400 1 OF 1 R02M00 TRY4` | 4100 | 33 | 49,062 | 3 (export pooled with TRY2, TRY 3) | 13669, 19644, 25743; on its own (26 decoded passes): 5, adding 14673 and 21340 |
| 2026-12-28 | `cobol-slr5-try1` | SLR5 | 5 | — | — | stopped after track 2: read at speed index 14 (the cartridge byte), reverse track 1 unreadable (quality 2–3); see [SLR5.md](SLR5.md) |
| 2026-12-28 | `cobol-slr5-try2` (`--no-combine`) | SLR5 | 18 (12 decoded) | 49,062 | **2** | 19644, 25743; speed index 12; quality track 0: 44, track 1: 21, track 2: 48 |

Export (TRY4 pooled and cobol-slr5-try2): 46,664 records, 138 tapemarks, 23,891,968 bytes.

**4100 vs SLR5** (`compare_projects.py` TRY4 against cobol-slr5-try2, each run on its own): 49,057 blocks good on
both and **byte-identical**, **0 different**, 3 good only on the SLR5 (13669, 14673, 21340), 0 good only on the
4100, 2 bad on both (19644, 25743).

**Best result: 2 bad blocks, 19644 and 25743**, both in file025 (`P5728SS1.A01`, track 1 blocks 2483 and 8582).
Bad on both drives in 38 passes between them, and too damaged for the multi-pass rebuild: most likely damage
on the tape itself. Earlier cross-read of the 4100 runs: only record 3712 of file025 differs between reads (the
record holding 19644). Every other saved object is complete.

---

## 5728-SS1 R02M00 2 OF 3

IBM OS/400 (5728-SS1, release 2) distribution, volume 2 of 3. QIC-120; data through track 10 (last tape block
181,817). Write-protected.

| Date | Project | Drive | Passes | Tape blocks | Bad | Notes |
|---|---|---|---|---|---|---|
| 2026-12-28 | `5728-SS1 R02M00 2 OF 3` | 4100 | 41 (survey, position; no re-reads) | 181,817 | 2,806 (export 08:14) | survey: 1,857 bad; track 9's numbering re-based (`redecode_pass.py --rebase 9`); damage spread over tracks 0 onward (first bad blocks 10775…16189 on track 0, then 17517… on track 1) |

Next: a run on the SLR5, then `compare_projects.py` against this one.

---

## SAVSYS volume 1 (1994) — volume `SAVSYS0`

OS/400 SAVSYS, volume 1 (volume label `SAVSYS0`, `R01M00`), written 1994-09-07 (labels: day 94250). QIC-120,
15 tracks, all holding data (track 14 partly), ~17,760 blocks per track. Write-protected. The volume ends in an
`EOV1` label: `QSS1.L2924.A01` continues on volume 2.

Content: 26 tapemarks; labelled files `QFILEIML`, `QFILEMCD` (57.7 MB), `QFILEIPL`, `QFILEIN`, `QFILE`, `QSYS`
(44.0 MB), `QSS1.L2924.A00`, `QSS1.L2924.A01` (continues).

| Date | Project | Drive | Passes | Tape blocks | Bad | Notes |
|---|---|---|---|---|---|---|
| 2026-12-28 | `20261228-181743` survey | SLR5 | 24 | 263,246 | 3,370 in 400 regions | 259,612 good + 293 recovered |
| 2026-12-28/29 | same, re-reads | SLR5 | 103 in all (90 decoded) | 263,246 | **638** | whole-track re-reads of every damaged track (round 1), round 2 stopped twice when the tape bound on track 3 near BOT; the tape is now shedding its coating (on the brake band) and will not be read again |

Final export (2026-12-29, with `repair_block.py`): 257,809 records, 26 tapemarks, 131,998,208 bytes, **638 bad**
(10 blocks rebuilt offline from 2–5 damaged copies each, expected false matches ≤ 0.044 each):

| Object | Bad | |
|---|---|---|
| `QFILEMCD` (file004) | 381 | **302 never captured** (track 6, tape blocks 118340–118641: an analyzer dropout in the survey, then never re-read — see below), 78 CRC-bad, 1 missing |
| `QSS1.L2924.A01` (files 022–024) | 213 | 211 CRC-bad, 2 missing |
| `QSYS` (file016) | 41 | 40 CRC-bad, 1 missing |
| `QFILEIML` data (file001) | 3 | CRC-bad |

By track: 0: 8, 1: 12, 2: 10, 3: 31, 4: 11, 5: 9, **6: 307**, 7: 6, 8: 6, 9: 13, 10: 6, 11: 7, 12: 7, **13: 192**,
14: 13.

The 302-block stretch on track 6 was not damage: the survey's capture dropped out there (pass 9 ended at
118339, the resumed pass 10 began at 118642). The plan gave track 6 region passes, but all whole-track rounds
came first and the tape gave out in round 2 before any region step ran. Fixed 2026-12-29: plans now go round by
round, and stretches never seen at all come first.

---

## Scratch cartridge (QIC-120, track 0 only)

Expendable test cartridge with data on track 0 only, used for drive bring-up, head-offset sweeps and SLR5
tests (projects `scratch-t`, `scratch-test1`…`3`). SLR5, 2026-12-28: 2,000 blocks read over SCSI were
byte-identical to the flux decode of the same pass. Not an archive tape; no results kept here.
