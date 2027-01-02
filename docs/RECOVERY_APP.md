# qicrecover — guided tape-recovery application

A desktop application that walks the user through recovering a fragile QIC cartridge on the Tandberg TDC 4100:
a non-stop survey of every track, a visual map of the tape, a proposed plan of gentle re-reads of the damaged
regions, and export of the result. It follows [READ_STRATEGY.md](READ_STRATEGY.md).

Platforms: Ubuntu (Wayland) first, macOS and Windows. GUI toolkit: **Qt 6 via PySide6**.

**Status (2026-12-13):** the simulator, engine, engine server and GUI work end to end (tests in
`tests/test_recover_engine.py`). The real-drive backend (`qicrecover/real.py`) is **experimental and untested on
hardware**: it can only survey track 0, because head seeking to other tracks over the service port is not done yet.

![Ready to start (simulated drive)](recovery-app/start.png)

The window has a header, a stepper, the tape map, a right-hand column and a footer.
- **Header:** the cartridge (format, tracks, blocks per track), the engine connection and whether the tape is
  moving, and **STOP TAPE**. STOP is outlined while the tape is stopped and solid red while it moves.
- **Stepper:** **Setup → Survey → Damage map → Re-read plan → Gentle re-reads → Export**. Finished steps
  show ✓ and can be revisited. Later steps unlock as each one is finished.
- **Tape map (the main card):** tracks as rows, BOT to EOT left to right. Good blocks are muted green, so
  damage stands out: red for bad, blue for recovered. Rows with no data are dashed. The good / recovered /
  bad counts are in the card header. Hover any block for its read history; click a region to select it,
  and its summary appears under the map.
- **Right-hand column, step card:** "Step n of 6", what the step does, one main button, the result, a
  progress bar with time left while it runs, and Back / Next. Only one button is highlighted at a time: the
  step's action until it is done, then Next. While a survey or re-read runs, the action becomes **Pause after
  this pass**, which stops cleanly between passes, never mid-pass (STOP is for emergencies).
- **Right-hand column, live card:** a phase badge (READY, SURVEY, POSITIONING, RE-READ, RESTING, DECODING,
  DONE, PAUSED, STOPPED, SAFETY STOP), a headline such as "Region 9, track 3: attempt 1 of 2", and a
  live line such as "Run-up: 107 blocks before the damaged area" or "Now attempting recovery of block
  2,218". It also shows the attempt strip (run-up → damaged blocks → run-out with the head moving along
  it) and the rest countdown. Below that is the results feed, newest first: one line per track during the
  survey, and one line per damaged block after each re-read, e.g. "✓ 781 recovered on try 2 · offset +1 ·
  PLL retry" or "✕ 230 4 of 512 bytes still failing · try 2". When nothing is running, this card says what
  the current step will do next.
- **Right-hand column, Manual tape control:** collapsed to one line until needed. After a tape-slip safety
  stop it opens, turns red and moves up under the step card.
- **Footer:** the latest log line and the project folder. **Log** expands the full log.

At 90 ips a block passes the head in about 5 ms, so a damaged region goes by in a fraction of a second, and
blocks are decoded after each pass, from the capture. The strip shows the head crossing the region live; the
per-block results arrive as soon as the pass is decoded. "Bytes still failing" are the bytes lost in every
read so far, which is what multipass repair cannot fill in.

![Survey running (simulated drive)](recovery-app/survey.png)

*Survey: one continuous pass per track, then a rest before the next track (which runs the other way).*

![Damage map after the survey (simulated drive)](recovery-app/map.png)

*After the survey: the brake-band zone shows as a column of damage near the start of the tape on every track,
plus an outer-wrap zone near the end and a few single-track defects.*

![Re-read in progress (simulated drive)](recovery-app/rereading.png)

*During the re-reads: plan progress and time left in the step card; the attempt strip and per-block results
in the live card.*

![After gentle re-reads (simulated drive)](recovery-app/after-rereads.png)

*After the plan (wear budget 2): most damaged blocks were recovered (blue); the worst of the brake-band zone is
still bad once its budget is used up, and the feed says how many bytes of each block are still failing.*

## Head offset, slip safety stop, manual jog, block history

**Head offset.** When the drive can do it, later re-read attempts move the head slightly off the track centre:
attempt 1 is centred, then +1, −1, +2, −2 steps, alternating direction as before (plan option "Vary the head
position"). An offset helps when the tape was written by a drive whose head sat slightly off, or when a defect
sits near one edge of the track. It does not help with damage across the whole tape width, such as the
brake-band zone. The **simulator** offers ±2 steps. The **real drive** (2026-12-14) offers −4, −2, 0, +2, +4
firmware units (QIC-120: 1 unit = 2.375 steps, tracks about 40 steps apart), set through the service port with
the firmware's own routines `$7A59` and `$7ACF`. ±4 is the firmware's own read-retry range; wider offsets would
read the neighbouring track on a full tape. The head is moved only while the tape is stopped, checked against
the expected stepper position, and put back on the track centre when the engine closes. Track 0 only for now.

**Tape-slip safety stop.** After every pass the engine compares the drive's position counter with where the
decoded blocks actually are on the tape. If the counter drifts by more than 20 counts plus 2 % of the distance
travelled, the capstan is moving more than the tape: the tape is slipping, usually because it is loose in the
cartridge. The engine then:
- stops and **locks automatic reading** (Survey and Run plan are refused);
- keeps the blocks already decoded (they are CRC-checked, so they are still good);
- leaves the interrupted step unfinished so Retry can resume it.

The other safety stop is the capture dying while the tape moves; that one needs only Retry.

**Manual tape control** (the collapsible box in the right-hand column; it opens by itself after a safety stop):
- **Jog reverse / Jog forward**, 0.25 to 2 s per press, slow (about a third of read speed) when the drive
  supports it. Use them to take up the slack while watching the reels through the cartridge window.
- The capture runs during every jog (nothing moves without it).
- Then **Retry**: optionally re-zero the position counter first by winding back to BOT on the current track (the
  counter reads −120 at BOT), then resume the interrupted survey or re-reads.

Status: on the **real drive** the slip check is not active yet. It needs the position counter recorded during
motion (live polling of $3563), which is still on the roadmap. Jog runs at normal speed until a slower speed
index is tested, so the GUI warns to keep presses short.

**Block history on hover.** Hovering a track shows the block under the cursor and its state. For a bad block it
shows how many bytes are still failing, plus the region it belongs to. It also lists every read of that block:
pass, survey / position / re-read, direction, head offset, and the result (OK and how, or how many bytes were
bad). When one pixel covers several blocks, it shows the worst one and the counts for the rest.

![Tape-slip safety stop (simulated)](recovery-app/slip-safety-stop.png)

*Simulated slip (`--sim-slip-after 4`): automatic reading is locked, and the manual controls open in red under
the step card, offering jog and retry.*

![Block history on hover (simulated, tape written one step off-track)](recovery-app/hover.png)

*Hovering a brake-band block: its reads so far (survey, travel and re-reads, with direction and head offset) and
how many bytes are still missing.*

## Manual recovery

You can work on any damaged region by hand, at any time the engine is idle: click the region on the map,
then **Recover this region…** on the bar under it. A recovery card takes the place of the step card; **Close**
returns to the wizard. The card has two parts.

**Head alignment** (only when the drive can offset the head). The engine finds a stretch of good tape just
before the region, in the direction the head approaches it: run-up, 60 measured blocks, run-up, margin. At each
head offset the drive offers it does one pass towards the region, stopping short of it, and one pass back,
and records the failed blocks and the timing quality of the good blocks. Blocks of any other damaged region
inside the window are left out. The damaged blocks themselves are never read, and these passes do not count
against the region's wear budget. The chart fills in as each offset is measured.

The best offset is the middle of the **plateau**: the offsets whose failed-block rate is within 1 % of the
cleanest offset and whose 10th-percentile quality is within 3 points of the best. This is the floppy "centre
between the fall-offs" rule. It does not pick the highest median, because on the real drive the median is flat
across the whole usable window and only the edges move it (see
[READ_STRATEGY.md](READ_STRATEGY.md#head-offset-sweeps-2026-12-14)). The result says whether a fall-off was
actually seen on each side; when none was, the best offset is the middle of the range tried, not a measured
centre. If the region is too close to an end of the tape on its approach side,
the far side is used. The result is saved in the project and pre-selects the re-read offset.

**Re-read.** Choose the head offset and the number of passes (1–5). Reads are always in the track's own
direction: neither the 4100 nor the SLR5 decodes a track read against the direction it was written in (0 blocks
in every test), so the direction and "alternate direction" choices were removed on 2026-12-29. Before you start,
the card shows what the read will cost the tape (see *Manual mode* below); after it, what it recovered. Each pass uses the same gentle motion as the plan: run-up, one smooth pass
through the region, carry on past it, with rests in between. Passes that would go over the region's wear
budget need a confirmation that shows how many times the tape has already passed over it. While it runs,
the card's button becomes **Pause after this pass**. The live card shows progress and per-block results as
usual. When every block in the region is recovered the region drops off the map and the card says so.

Safety stops behave as elsewhere. After a slip stop during manual work, **Clear the safety stop** (in Manual
tape control) re-zeroes the counter at BOT and unlocks.

![Manual recovery: alignment measured (simulated tape written one step off-centre)](recovery-app/manual-recovery.png)

*Alignment on a simulated tape written one head step off-centre: quality peaks at +1, which the re-read
then uses.*

![Manual recovery: region recovered](recovery-app/manual-recovered.png)

*One re-read pass at +1 recovered all 10 damaged blocks of the region.*

**Real drive:** offsets −4, −2, 0, +2, +4 units (since 2026-12-14).

## Running it

### Install (Ubuntu/Debian)

```bash
scripts/install_qicrecover.sh          # asks before each step that needs sudo; --yes to skip questions
qicrecover                             # start window: real drive or simulator, service port, tape device, project
qicrecover --sim                       # straight to the simulator
qicrecover --real --serial /dev/ttyUSB0 --project ~/qic-projects/cart001   # no start window
```

The installer:
- installs the system packages: `python3-venv`, `sigrok-cli`, `sigrok-firmware-fx2lafw`, `mt-st`, `libxcb-cursor0`
  and the Inter / JetBrains Mono fonts;
- adds you to the `dialout`, `tape` and `plugdev` groups (service port, `/dev/nst0`, FX2 analyzer); log out and
  back in afterwards. With `tape` access the app runs `mt`/`dd` without sudo;
- adds a udev rule setting FTDI adapters' latency timer to 1 ms;
- creates the venv `~/venvs/qicrecover` with wheels that run on this CPU (below);
- checks that numpy, numba and Qt really start;
- installs the `~/.local/bin/qicrecover` launcher and two menu entries (real drive, simulator).

It is safe to run again (after a `git pull`, for instance). `--no-system` skips everything that needs sudo.

**Older CPUs (no SSE4.2/POPCNT, e.g. Core 2 Quad Q6600):** numpy ≥ 2.4 and PySide6 ≥ 6.10 wheels need an
x86-64-v2 processor and die with "Illegal instruction" / "Incompatible processor". PySide6 < 6.10 does not
support Python 3.14. The installer therefore uses `numpy<2.4` and:
- on Python ≤ 3.13: `PySide6<6.10` from PyPI;
- on Python 3.14 or newer: Ubuntu's own PySide6 packages (`python3-pyside6.qt*`, in 26.04 universe), with the
  venv created using `--system-site-packages`.

Check a CPU with `grep -o -w sse4_2 /proc/cpuinfo | head -1` (no output = older CPU).

### By hand (any OS; macOS/Windows: simulator only)

```bash
python3 -m venv ~/venvs/qicrecover && . ~/venvs/qicrecover/bin/activate
pip install -r qicrecover/requirements.txt
python -m qicrecover.gui --sim                    # simulated drive and cartridge, nothing touches hardware
python -m qicrecover.gui --sim --speedup 200      # faster simulated time
python -m qicrecover.gui --sim --sim-slip-after 6 # the tape goes slack after 6 motions (try the jog/retry flow)
python -m qicrecover.gui --sim --sim-write-offset 1   # tape written one head step off-centre
python -m qicrecover.gui --real --serial /dev/ttyUSB0 --project ~/qic-projects/cart001   # experimental
```

Each run uses a project folder (default `~/qic-projects/<date-time>`); give the same `--project` again to resume.
On Ubuntu the GUI runs natively on Wayland; if Qt complains about the "xcb" plugin, install `libxcb-cursor0`.
The design uses the Inter and JetBrains Mono fonts when they are installed (`sudo apt install fonts-inter
fonts-jetbrains-mono`); otherwise it falls back to the system fonts.
The engine can also run alone: `python -m qicrecover.server --sim --project DIR --port 47401`, and a GUI can attach
with `python -m qicrecover.gui --connect 47401`.

Headless self-test with screenshots:
`QT_QPA_PLATFORM=offscreen python -m qicrecover.gui --sim --speedup 600 --blocks-per-track 3000 --project /tmp/p --screenshot /tmp/shot`.

### Real drive (experimental)

`--real` drives the TDC 4100 through the service port (`--serial`), `mt`/`dd` on `--tape` (default `/dev/nst0`;
run directly when you are in the `tape` group, otherwise through `sudo -n`), and the FX2 analyzer at 16 MHz
through `sigrok-cli`. What it does, and what is checked:

- **Setup** first sets the drive's own **read retries to 1** (SCSI mode page 01h, read back to confirm; needs
  `sg3-utils`) and refuses to read if that fails, so a weak spot at the start cannot set off the drive's
  stop / back up / re-read cycles. The setting is not saved: the drive returns to 24 at power-up. Then it
  primes the drive (rewind, one-block SCSI read, rewind) so it sets its read speed and read channel
  and identifies the cartridge. The format comes from the drive's last-track index: 14 = QIC-120, 17 = QIC-150.
  Anything else (not identified, or another format) stops setup with a message. The one-block read is the only
  SCSI read, and the drive's own retries apply to it.
- **Passes** use the service-port motion commands (`$40`/`$41`/`$42`) at the cartridge's read speed. A whole-track
  pass has no stop point: the drive stops by itself at BOT/EOT, and the backend ends the pass when the position
  counter stands still for a second. No single motion may run longer than 150 s. Asking to move further into
  the end the tape is already standing at is a zero-length motion, not a command the drive would refuse.
- **Head**: tracks 0 to the last track, offsets ±4 units, moved only with the tape stopped and checked against
  the expected stepper position; back on the track centre when the engine closes.
- **Position and slip check**: the counter `$3563` is polled during every pass together with how far the capture
  file has grown, so every decoded block gets the counter value of the moment it passed the head. The engine's
  slip check compares the two. The counter is referenced to the engine's coordinates at BOT after the prime, and
  per track from the blocks of each pass that starts at an end of the tape.
- **Capture dropouts**: on 2026-12-14 the FX2 analyzer stopped by itself (`sigrok-cli` exit 0, "SR_DF_END") in
  about 3 of 15 long passes, only ever while the tape was moving, with or without the app; 12 minutes of
  capture with the tape stopped had none. A ground loop through the probe and USB shield is the suspect. The
  app stops the tape, keeps what the partial capture holds, and after the usual rest carries on from where the
  tape stopped, in the same direction, with a new capture: up to 3 times per pass, then a safety stop.
- **Missing blocks**: a block that leaves no trace at all (header too damaged to decode, or tape that passed
  the head while the capture was down) is marked bad after the track's survey if its number lies between the
  track's lowest and highest good blocks. It then belongs to a damaged region and is re-read like the rest.
- **Captures**: about 16 MB per second of tape motion, so roughly 1.5 GB per whole track and 20–25 GB for a
  15-track survey. A capture is refused when less than 3 GB is free. Decoding a whole track takes a few minutes
  on an older CPU.

Tested on the drive: head offset and seek on track 0, forward passes. Not yet run end to end in the app: run it
on a scratch cartridge (write-protected) before a tape that matters.

### Simulator settings
`SimDrive` models what we measured on the real drive: QIC-120 geometry (15 tracks, serpentine; ~2.68 counter
counts per block), the speed index 6 / wrong read channel after power-up until a prime read, motor ramp, the
analyzer occasionally dropping out, a brake-band damage zone across all tracks near BOT (the 230/231 pattern),
an outer-wrap zone near EOT, random single-track defects, wear that gets worse with each pass, damaged reads whose
lost bytes differ between passes (so multipass repair can work), and optional tape slip. GUI flags
`--speedup` and `--blocks-per-track` choose how fast and how big it is.

## Layers

```
 GUI (PySide6)                      thin: shows state, asks for approval, big STOP button
   |  JSON lines over 127.0.0.1 TCP (events pushed, requests answered)
 Engine process (qicrecover.server)  owns the workflow, the project folder and ALL safety rules
   |  Python API
 Drive backend                       SimDrive (simulator)  |  RealDrive (service port + SCSI + analyzer)
```

- The engine runs as its own process. If the GUI disconnects or crashes while the tape is moving, the engine
  stops the tape. The engine can also be driven from the command line or a script.
- Safety lives in the engine, not the GUI: the GUI can ask for anything; the engine refuses what is unsafe.

## Drive backend API (`qicrecover/drive.py`)

| Call | Meaning |
| --- | --- |
| `open()` / `close()` | connect (unlock service port, check analyzer) |
| `cartridge()` | format, track count, blocks per track (estimate), track length in position counts |
| `prime()` | one-block SCSI read + rewind: sets speed index and read channel for the cartridge |
| `seek_track(n)` | move the head to track n (`$7ACF`; real backend: track 0 only until the register call is done) |
| `position()` | physical tape position in counts (`$3563`), readable while moving |
| `start_capture(path)` / `stop_capture()` | analyzer on/off; `capture_alive()` for the interlock |
| `move(direction, speed_index)` / `stop()` | service-port motion (`$40`/`$41`/`$42`) |
| `readings(capture)` | decode a capture into block readings (track, address, position, ok, bad bytes, source) |

Both backends implement it. The simulator runs in accelerated time (configurable).

## Simulator (`qicrecover/sim.py`)

Models what we have measured on the real drive:

- **Tape**: tracks (15 for QIC-120), blocks laid out along each track at ~2.7 position counts per block after a
  lead-in, serpentine directions (even tracks forward, odd reverse), BOT/EOT zones.
- **Damage**: a brake-band zone at the same physical position across all tracks plus scattered small defects;
  each region has a severity that **grows with every pass** over it (as block 230/231 did).
- **Reading**: each pass gives every block it crosses a reading; in damaged regions a reading fails with a
  probability from severity, direction and speed, and a failed reading has a random set of damaged byte
  positions — so multi-pass merging can succeed when different passes lose different bytes, and fails when
  they lose the same bytes, exactly like the real decoder.
- **Drive quirks**: service port locked at power-up; motor speed index and read channel on the wrong setting
  until `prime()`; analyzer that occasionally quits; position counter; motion takes time to reach speed.
- **Slip**: optional injected slip so the interlock can be tested.

A protocol-level fake (virtual serial port answering the real byte protocol) is used by the service-port tools'
tests; the GUI and engine use the simulator through the backend API.

## Engine (`qicrecover/engine.py`)

### Project folder (one per cartridge)
`project.json` (cartridge, settings, state), `blocks.sqlite` (every reading and the merged state of every
block), `passes/` (one capture per pass + its decode), `motion.log` (every motion command with time, position,
reason), `export/` (SIMH `.tap`, report).

### Workflow (state machine)
1. **Setup** — open backend, checks (analyzer idle check, port unlock, write-protect confirmation by the user),
   `prime()`.
2. **Survey** — for each track: seek, one non-stop pass in the track's direction end to end, capture, decode,
   record. Order: tracks with the most good data first (all tracks in order on first use).
3. **Map** — merge readings per block; group bad blocks into **regions** by physical position (brake-band
   damage lines up across tracks).
4. **Plan** — for each region propose re-reads within its **wear budget** (default 3 extra passes): approach
   from a run-up, pass through, margin past, stop gently; alternate direction; rest between actions.
   The user approves the plan (or edits budgets).
5. **Re-read** — execute the plan step by step with visible rest countdowns; stop re-reading a region as soon
   as its blocks are recovered.
6. **Export** — assemble logical records, write `.tap` and a report (good / recovered / lost blocks per track).

### Interlocks (enforced in the engine)
- the tape never moves unless the capture is running; capture dies → stop immediately
- every exit path stops the tape (exceptions, STOP request, GUI disconnect)
- wear budget per region; passes counted from the motion log
- minimum rest between motions (default 20 s) and before reversing
- no reversals within the end zones (near BOT/EOT) except at track ends
- slip check: physical position progress vs block-address progress; mismatch → stop, rest, pause plan
- user STOP always wins

## IPC protocol (`qicrecover/server.py`)
JSON objects, one per line, over `127.0.0.1` (works the same on Linux, macOS, Windows).
Requests `{"id": 7, "cmd": "survey", "args": {...}}` → replies `{"id": 7, "ok": true, "result": ...}`.
Every message from the engine is broadcast to all clients; replies are `{"event": "reply", "id": 7, "ok": true,
"result": ...}`. Commands: `setup {write_protected}`, `survey {tracks?}`, `make_plan {budget?}`, `run_plan`, `jog`, `retry`,
`export`, `measure_alignment {region, offsets?}`, `manual_reread {region, direction, offset, passes, alternate,
confirm_over_budget}`, `manual_track {track, passes, offset, confirm_over_budget}`, `first_look` (long-running, one
at a time), and `status`, `map {quality?}`, `activity`, `block_info`, `estimate_read {region | track, passes}`,
`ack_condition`, `settings {...}`,
`pause` (finish the current pass, then stop), `stop`, `shutdown` (immediate).
Events: `state`, `log`, `activity` (phase, headline, sub-line, progress), `head` (track, position, direction,
block address, a plain-language detail line, and during re-reads the run-up/region/run-out strip), `detail`
(e.g. "decoding the capture"), `results` (per-track survey lines, per-block re-read outcomes with bytes still
failing), `motion`, `pass`, `rest` (seconds left and why), `map`, `condition` (the condition monitor's warning), `idle`. The server clears its busy flag before
it sends an action's reply, so the next action can be sent at once. If the last client disconnects while the tape is moving, the engine stops it.

## GUI (`qicrecover/gui`)
- `main.py`: the window: header, stepper, map card, right-hand column (step card, live card, manual control),
  footer and log. It also holds the wizard state (which steps are done and which are reachable).
- `theme.py`: the one dark palette, fonts (Inter if installed, else the system sans; JetBrains Mono / Ubuntu
  Mono / DejaVu Sans Mono for numbers) and the Qt stylesheet. Colour is reserved for data and status.
- `widgets.py`: cards, step pills, phase badge and the collapsible section. `tapemap.py`: the painted map.
  `activity.py`: the live card and the manual control body. `conn.py`: JSON-lines socket to the engine.
  `shot.py`: headless walkthrough with screenshots (`--screenshot PREFIX`, `SHOT_SCENARIO=slip`).
- Launch: `python -m qicrecover.gui --sim` (starts an engine with the simulator) or `--real --serial /dev/ttyUSB0`.
  Simulator options: `--sim-slip-after N`, `--sim-write-offset STEPS`, `--sim-dropout RATE`,
  `--sim-head-fouling N` (oxide on the head after N passes: every block scores lower).

## Export: several reads of one cartridge (2026-12-27)

The Export step works from the stored captures alone, so the tape does not move. It does three things:

1. It decodes every pass of the project. Passes decoded before are reused from `export/cache`.
2. It pools those reads with every other project in the same folder that holds the **same cartridge**. A
   cartridge is recognised by a fingerprint: a hash of the contents of its first 16 tape blocks, which is
   stored in `project.json` after the first export. So starting a fresh project to read a tape again, as
   COBOL-400 TRY2, TRY 3 and TRY4 did, adds reads rather than starting from nothing.
3. For each block that no read got right, it tries the widened rebuild from all the damaged copies (see
   `qicrecover/repair.py`). The rebuild uses votes that include flagged values, fixes the known header bytes,
   and widens the most uncertain bytes first. It accepts a block only if exactly one combination passes the
   CRC-16 within 3,276 combinations, which keeps the expected number of false matches at 0.05 or less.

The output goes to `export/tape.tap` (SIMH, bad records flagged), `export/fileNNN.bin` (one file per tape file)
and `export/report.txt`. The report lists the passes used, each block still bad (with its track and the tape
file and object it belongs to, taken from the IBM standard labels), and the decoded labels.

From the command line, `tools/export_project.py PROJECT` does the same. `--also` names other projects
explicitly, and `--no-combine` uses the project's own reads only. `tools/repair_block.py` shows the rebuild
for single blocks in detail.


## Whole-track re-reads (2026-12-28)

Region-by-region re-reads suit a track with a few isolated bad spots. On a track with damage all along it
(SAVSYS volume 1, track 13: 597 bad blocks) every region costs a positioning pass, a run-up, the read and a stop,
per attempt - more starts and stops, and usually more travel, than reading the whole track again. The plan now
decides per track (`Engine._whole_track_choice`):

- **Automatic** (default): whole-track passes when the track has `whole_track_min_regions` (8) or more damaged
  regions, or when one round of its region passes (run-up and margin included, plus the positioning pass back
  when the drive can only read in the track's own direction) would travel at least `whole_track_travel_frac`
  (75 %) of a whole pass and its return.
- **Whole track** / **Regions only**: for every damaged track; plus a list of tracks that always get whole passes.

A whole-track step reads the track start to end in its own direction (positioned first if needed, like the
survey) and counts as one attempt for every region on it, within the same wear budget. The plan lists the
whole-track steps first, round by round, then the region steps; the plan summary names the tracks and why.


## Analyzer sample rate (2026-12-28)

With the SLR5 the FX2 analyzer dropped out far more often than with the 4100 (`SR_DF_END` after 8-69 s, several
times per track; no USB disconnect in `dmesg`). fx2lafw ends an acquisition when its small on-chip FIFO overflows
because the host did not take the data quickly enough, and 16 MS/s (16 MB/s) is near what this host's USB 2.0
controller sustains; at 24 MS/s on 2026-12-11 the capture died within a second of the motor starting. The rate is
now an option: `qicrecover --real --rate 12m ...` (about 10 samples per 833 ns bit cell; the synthetic round-trip
test decodes QIC-150/120 at 12 MS/s). Each capture records its rate in `CAPTURE.rate`; the export, the app's
decode and `redecode_pass.py` read it from there (captures without one are 16 MS/s), so one project can mix rates.

Captures can also go to RAM first: `qicrecover --real --capture-tmp /dev/shm ...`. sigrok-cli writes the raw
samples there and the file is moved into the project's `passes/` folder when the motion ends (a few seconds per
GB, during the rest). If sigrok-cli's file writes ever block on a busy disk, it stops servicing the USB transfers
and the FX2's FIFO overflows; a RAM file never blocks. It needs 2.5 GB free in that folder (a whole track at
16 MS/s is about 1.2 GB), else the capture goes straight to the project as before. Captures are raw 1-byte-per-
sample binary (`-O binary`), not `.sr` session files: no compression work while streaming.


## Two fixes from SAVSYS volume 1 (2026-12-29)

**Stray block numbers.** A re-read of track 13 (timing quality 12) produced one false "good" block at track
position ~49,269 on a track of ~17,760 (a CRC match on a garbled block, or a garbled number). `_learn_size`
grew blocks_per_track to 49,270; after a restart `_mark_missing` filled the gap with ~31,000 "missing" bad
blocks, and the map, the damage regions and the plan (144 steps) with them. Now `Engine._trim_wild` drops good
block numbers that lie more than 1,024 beyond the rest of their track in groups of at most 3 (back to unread,
flagged doubtful; the readings stay in the database), removes "missing" marks outside the real range, puts
blocks_per_track and the track's highest tape number back, and on load rebuilds the map and asks for a new plan.

**Window freezes.** A results event carried one item per damaged block of the pass, and the activity panel
built a row widget for every item before trimming the list to 300: a whole-track re-read of that track sent
~32,000 items and the window stopped responding. The panel now counts all items and draws only the newest 300
(40,000 items: 0.3 s); the engine sends every recovered block and at most 400 items per event, with the full
counts, and one event per whole-track re-read. `map_data` groups the blocks once instead of once per track.

**One engine per project and per drive.** On 2026-12-29 two windows were open on the same project and drive
(the first had stopped responding and was force-quit, which left its engine running); the drive got reset and
rewound. The engine now takes exclusive locks on `PROJECT/.engine.lock` and, for a real drive,
`/tmp/qicrecover-ttyUSB0.lock` and `/tmp/qicrecover-nst0.lock` (released by the OS when the process ends, however
it ends). A second engine exits at once (code 3) and the window says which one holds it. An engine started by a
window (`--exit-with-parent`) stops the tape and shuts down within a second when that window is gone.


## Condition monitor, timing-quality map, first look, manual mode (2026-12-29)

Added after SAVSYS volume 1, which bound up twice and then started shedding: the tape's condition is hard to
see (most of it is wound on the reels; shedding shows only on the brake band and the head swabs), so the app
now watches it through the one thing it measures on every block, the **timing quality** of clean reads
(`qicflux.quality`).

**Condition monitor** (`qicrecover/condition.py`, `Engine._watch_quality`). After every pass at the track
centre, each block that read cleanly now and on an earlier pass is compared with itself: same block, same drive,
same head position, so the tape's own ups and downs cancel out. The pass is also cut into six stretches. A
warning needs the median to fall by at least 4 points and by at least 20 % (`condition_drop_points`,
`condition_drop_frac`):

- **all along the pass** (the whole-pass median, and at least 4 of the 6 stretches): the head first. Oxide on
  the head lowers every block. Clean it and look at the swab; if a clean head does not bring the quality back,
  the whole tape is wearing.
- **in one stretch** only: that stretch of tape (shedding or a crease), with its block numbers.

Each pass is also compared with the block's first clean read, which catches slow wear that no single pass
shows. The survey has no earlier reads of the same blocks, so there each track is compared with the first two
tracks surveyed in the same direction (the two directions score differently on some drives). Passes at a head
offset are left out: off-centre, every block scores lower anyway.

A warning is logged, shown in a bar above the map, and stops the work after the current pass (the survey:
before the next track). Nothing that moves the tape runs until you confirm that you have checked the head and
the tape (**Checked: continue**, or the question asked when you start the next read). The warning is kept in the
project if the app is closed. Settings: `condition_monitor` (on), `condition_drop_points` (4),
`condition_drop_frac` (0.20). Every pass with enough blocks logs its comparison ("timing quality 21 on 812
blocks read cleanly before (previous read 22)"), so the trend is in the log even without a warning.

**Timing-quality map.** **Timing quality** above the map switches the map from block status to the timing
quality of each stretch's latest clean read, in five steps of one colour: dark is typical for this tape, light
is weak. The steps are fractions of the tape's own typical quality (the median of every block's latest clean
read), so the map means the same on drives with different quality scales. Bad blocks stay red on top. Weak tape
next to a damaged region is where a re-read is least likely to help, and a light stretch that was dark earlier is
tape getting worse. The engine sends the layer only when asked (`map {quality: true}`), 600 stretches per track,
recomputed once per pass.

**First look.** On the Survey step, before the first track: **First look** reads the first 5 % of track 0
(`first_look_frac`, at least 200 blocks) in one smooth pass and stops, then reports blocks read, bad blocks and
timing quality. Look at the brake band (oxide shows there first) and, if you want to, wipe the head and look at
the swab, before committing the tape to a full survey. Taking the cartridge out is fine, but the drive rewinds
it when it goes back in, so run Setup again: the app asks before the survey starts. The short pass does not set
the cartridge's block spacing (too short to measure it from).

**Manual mode.** On the Gentle re-reads step, tick **Manual: I choose what to read next**. A plan that is
running stops after the current pass; the plan itself is kept, and unticking Manual goes back to it (**Continue
re-reads**). In manual mode:

- click a **damaged region** to re-read it (the recovery card above, with head alignment), or
- click a **track number** to read the **whole track** in one continuous pass in its own direction, as in the
  survey. That counts as one attempt for every damaged region on it.

Before you start, the card shows the **cost to the tape**: feet of travel (moving there included), motor starts,
and time with rests, from the last known head position (`estimate_read`; the drive is not asked). After the
read it shows what was recovered, what is still bad, and the timing quality of the blocks that were also read
cleanly before, against their earlier read. The condition monitor works here too. Track numbers can be clicked
outside manual mode as well: the bar under the map then offers **Read this track…**.

**Regions together** (2026-12-31). In manual mode, Shift-click a second damaged region on the same track to
take every damaged region from the first to that one (Ctrl-click adds or removes single regions), and read
them in one pass: from a run-up before the first to past the last, in the track's own direction
(`manual_span {regions, passes, offset}`), so nearby regions cost one approach and one pass instead of one
each. It counts as an attempt for every damaged region in between. The card shows the cost first and the
result after, and keeps following the group as regions are recovered.

**Move tape here** (2026-12-31). Select a region and press **Move tape here**, or right-click any spot on a
track: the tape winds so that block is at the head, in one smooth move with the capture running, and stops
(`move_to {track, addr}`). The target comes from where the survey saw the neighbouring blocks; the log and the
card say how far the tape coasted past it. With the cartridge out, that stretch of tape is at the front opening
where the head touches it - to look at it or clean it. The drive rewinds the cartridge when it goes back in, so
run Setup again afterwards (resuming in place still needs a firmware change: [ROADMAP.md](ROADMAP.md)).

**New plan from here** (2026-12-31). Also on the Gentle re-reads step: plan again from where things stand,
manual reads included, giving every damaged region N more attempts on top of those it has had (`make_plan
{extra: N}`), whatever its earlier budget. It unticks Manual and leaves the new plan ready for **Run plan**; tick
Manual again at any time to take over, and make another plan afterwards.

![First look](recovery-app/first-look.png)

*First look on the simulator: 338 blocks from BOT, 16 bad in the brake-band zone.*

![Timing-quality map](recovery-app/quality-map.png)

*Timing-quality layer after the survey of an evenly worn simulated tape: dark all over, damage in red. Compare the
condition-monitor shot below, where the stretches read with a fouled head show up light.*

![Condition monitor](recovery-app/condition-monitor.png)

*Simulated head fouling (`--sim-head-fouling 22`): the plan stopped after the pass where every block scored
lower. The weak (light) stretch on track 3 is the run-up read with the fouled head.*

![Manual mode, whole track](recovery-app/manual-track.png)

*Manual mode: track 6 selected by its number, with the cost of a whole-track read.*

![Manual mode, after the read](recovery-app/manual-track-result.png)

*After the read: blocks recovered, still bad, and the timing quality of the blocks read cleanly before.*

## "Recovered by combining reads" is now CRC-checked (2027-01-01)

On 1989 SAVSYS volume 2 the app showed every block recovered, but the export left two bad (22,822 in #RPGLIB and
132,101 in QPDA). The app had counted a block as recovered when its failed reads broke in mostly different byte
positions (at most 2 shared) - a hint that combining them might work, not a check. The export runs the actual
search: it tries the plausible values of the uncertain bytes and accepts only a unique CRC-consistent block with
expected false matches of at most 0.05. For those two the search was too wide (10,752 combinations, odds 0.16;
and 16.8 million).

Now, on the real drive:
- every failed read keeps its bytes (payload, GCR flags, PLL-retry alternatives) in a `copies` table in
  `project.db`;
- when the hint says "combining might work", the engine runs the export's own search (`qicrecover/repair.py`, same
  0.05 limit, same block-type rules). Only a block that passes is shown recovered ("reads combined, CRC checked");
  otherwise it stays bad, marked "reads combined, but not CRC-consistent yet", and the plan keeps re-reading it;
- projects reopened after the change are checked again. Reads made before it kept no bytes, so blocks that relied
  on them go back to bad (the log lists them) until new reads or a clean read settle them. The export, which
  decodes every capture, remains the final word.

QIC-120 has no frame ECC (that came with QIC-525), so combining reads or a clean read are the only ways to get
a damaged block back. The simulator keeps the old hint (it has no bytes to check).

## Re-read plan in sweeps along the tape (2027-01-01)

The plan reads exactly what it did before (the same regions, the same number of attempts, round by round,
never-seen stretches first in each round, the same rests and wear budget), but in an order that moves the tape
much less:

- **Nearby regions read in one pass.** Regions on the same track, read with the same head offset and closer
  together than `merge_gap_counts` (4,000 counts, about 50 ft), become one "span" step: one run-up, one pass over
  all of them, one stop. Every region in it counts the attempt. A region that recovers or uses its budget is
  left out of later spans.
- **Elevator order.** In each round, forward tracks' reads go in position order from BOT to EOT, then reverse
  tracks' reads from EOT to BOT (starting at whichever end the head is nearer). Each read begins where the last
  one ended, so the head is usually already "on the way" and no separate approach move is made.
- **Whole-track passes** alternate forward and reverse, so each one starts where the previous one finished.

The plan page and the log show the cost: estimated feet of tape travel and motor starts, next to what the old
track-by-track order would have cost. On the simulator's test tape: 60 passes, about 5,350 ft and 103 starts,
against 69 passes, 12,600 ft and 107 starts. Setting `plan_order = "track"` restores the old order.

## Export manifest (2026-12-29)

Every export also writes `export/blocks.csv`: one row per tape block with its track, tape file and saved object,
where its data came from (`read`, `read (tracking-PLL retry)`, `combined from damaged reads`, `rebuilt from damaged
reads`, `rebuilt by tape ECC`, `bad (best damaged read ...)`, `missing (zero-filled ...)` or `tapemark`), and how
many reads of that block number there were, how many were CRC-good and how many saw a filemark. The report lists
the blocks rebuilt rather than read cleanly, and every tapemark with its evidence (reads that saw a filemark, of
them CRC-good, all reads) and the files either side, so a doubtful tapemark inside a file can be checked.

**Variable-length records (2026-12-29, evening).** The AS/400 wrote variable-length records, and a Tandberg
drive writing variable blocks in QIC-120/150 format puts a **control block** (control nibble 1) in front of every
logical record (TDC 4000 SCSI-2 spec, MODE SELECT block size 000000h). Decoded from SAVSYS 1994 volume 2:

| Control block byte | Meaning |
|---|---|
| 0 | 01h (standard QIC-120 control blocks have the drive type here: 04h/09h/0Fh) |
| 1-2 | record length, big-endian (80 for an IBM label, 24,576 for most AS/400 save records) |
| 3-5 | record sequence number, big-endian, consecutive from 1 across the volume |

The record follows in ceil(length / 512) normal data blocks; the rest of the last block is whatever was in the
writing drive's buffer (the "432 extra bytes" after each label). Volume 2: 309 control blocks, 309 records,
every one followed by exactly the right number of data blocks, sequence numbers 1..309 with no gaps, and every
EOF1 count equal to the number of records in its file. Against the old SCSI capture (ChatGPT's tape2tap-sg, TDC
4100): 306 of its 309 good-status records are byte-identical to ours; the other 3 were short reads (21,504,
3,584 and 22,528 bytes) of records we have whole, two of them from CRC-good blocks.

Volume 1 (5,410 readable control blocks): every file's record count now equals its trailer - QFILEIML 113,
QFILEMCD 2,349, QFILEIPL 3, QFILEIN 9, QFILE 1, QSYS 1,790, A00 1, A01 1,124 (EOV1) - with seven places where an
unreadable control block was bridged by the sequence numbers, including the 302 never-captured blocks on track 6
(7 records of 24,576, flagged bad). Against the old SCSI capture: 4,880 of its good-status records are
byte-identical to ours; 374 of its "good" records are short pieces of records we have whole; in 22 records the
old capture has one 512-byte block clean that we have bad (a source for filling those in).

Two decoder fixes came out of volume 1: a damaged block whose garbled type bits read "filemark" became a tapemark
(the two tapemarks inside A01); and a rebuilt block that came back with a block type the format never uses (14,
block 87783) broke a record in QFILEMCD (+30 records). Now only a CRC-good type nibble (or the filemark data
pattern) makes a tapemark, rebuilds with a reserved type are rejected, and a record whose end is confirmed by the
next control block (sequence number + 1) is kept whole even if a block inside it carries another type.

`--record-size auto` (the default, also in the app) rebuilds these records whenever the tape has such control
blocks, and writes 512-byte records otherwise. Where a control block is unreadable the export says so in the
report ("record boundaries not taken from a readable control block"): if the gap up to the next good control
block holds exactly the missing records at the file's usual record size (the sequence numbers say how many are
missing) they are rebuilt at that size and flagged bad; otherwise the blocks are written as 512-byte records,
flagged bad - which is what the drive itself does with a bad control block. `--record-size N` gives fixed N-byte
records. `tools/dump_physical.py` writes every physical block (control blocks included) to one file;
`tools/block_audit.py` lists them.

**Label check.** The report compares every labelled file's data length with its trailer (block count x block
length) and flags a difference, or more than one tape file between a header and its trailer (an extra
tapemark inside the data). With variable-length records it compares the number of records with the trailer's
count, which is a count of records.
