# qicrecover — guided tape-recovery application

A desktop application that walks the user through recovering a fragile QIC cartridge on the Tandberg TDC 4100:
a non-stop survey of every track, a visual map of the tape, a proposed plan of gentle re-reads of the damaged
regions, and export of the result. It follows [READ_STRATEGY.md](READ_STRATEGY.md).

Platforms: Ubuntu (Wayland) first, macOS and Windows. GUI toolkit: **Qt 6 via PySide6**.

**Status (2026-12-13):** the simulator, engine, engine server and GUI work end to end (tests in
`tests/test_recover_engine.py`). The real-drive backend (`qicrecover/real.py`) is **experimental and untested on
hardware**: it can only survey track 0, because head seeking to other tracks over the service port is not done yet.

The GUI is a six-step wizard: **Setup → Survey pass → Damage map → Re-read plan → Gentle re-reads → Export**.
Each step explains what will happen and has one main button. **Next** lights up only when that step is
finished, and later steps stay locked until then. Finished steps (✓) can be revisited with Back or by clicking
them. The large **activity panel** shows what the engine is doing right now. It has:
- a phase badge (SURVEY, POSITIONING, RE-READ, RESTING, DECODING, DONE, STOPPED, SAFETY STOP);
- a headline such as "Region 9, track 3: attempt 1 of 2" and a live line such as "Run-up: 107 blocks before
  the damaged area" or "Now attempting recovery of block 2,218";
- a strip for the current attempt (run-up → damaged blocks → run-out, with the head moving along it), the
  rest countdown and overall progress;
- a results feed (newest first): one line per track during the survey, and one line per damaged block after
  each re-read attempt, e.g. "Block 2,216: recovered on attempt 1 (combined 2 damaged reads)" or
  "Block 2,219: 4 of 512 bytes still failing after attempt 2".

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

*During the re-reads: the attempt strip, the plan progress and the per-block results.*

![After gentle re-reads (simulated drive)](recovery-app/after-rereads.png)

*After the plan (wear budget 2): most damaged blocks were recovered (blue); the worst of the brake-band zone is
still bad once its budget is used up, and the feed says how many bytes of each block are still failing.*

## Head offset, slip safety stop, manual jog, block history

**Head offset.** When the drive can do it, later re-read attempts move the head slightly off the track centre:
attempt 1 is centred, then +1, −1, +2, −2 steps, alternating direction as before (plan option "Vary the head
position"). An offset helps when the tape was written by a drive whose head sat slightly off, or when a defect
sits near one edge of the track. It does not help with damage across the whole tape width, such as the
brake-band zone. Status: the **simulator** supports ±2 steps. The **real drive** does not support it yet: it
needs the head-step routine worked out (service commands $43/$44 and the seek at $7ACF) and its step size
measured against the QIC-120 track pitch. Until then the real backend reports no offset capability and the
plan varies only direction.

**Tape-slip safety stop.** After every pass the engine compares the drive's position counter with where the
decoded blocks actually are on the tape. If the counter drifts by more than 20 counts plus 2 % of the distance
travelled, the capstan is moving more than the tape: the tape is slipping, usually because it is loose in the
cartridge. The engine then:
- stops and **locks automatic reading** (Survey and Run plan are refused);
- keeps the blocks already decoded (they are CRC-checked, so they are still good);
- leaves the interrupted step unfinished so Retry can resume it.

The other safety stop is the capture dying while the tape moves; that one needs only Retry.

**Manual tape control** (under the activity panel):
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

*Simulated slip (`--sim-slip-after 4`): automatic reading is locked; jog and retry are offered.*

![Block history on hover (simulated, tape written one step off-track)](recovery-app/hover.png)

*Hovering a brake-band block: five reads, including a re-read with head offset +1, still 3 bytes missing.*

## Running it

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
The engine can also run alone: `python -m qicrecover.server --sim --project DIR --port 47401`, and a GUI can attach
with `python -m qicrecover.gui --connect 47401`.

Headless self-test with screenshots:
`QT_QPA_PLATFORM=offscreen python -m qicrecover.gui --sim --speedup 600 --blocks-per-track 3000 --project /tmp/p --screenshot /tmp/shot`.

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
"result": ...}`. Commands: `setup {write_protected}`, `survey {tracks?}`, `make_plan {budget?}`, `run_plan`,
`export` (long-running, one at a time), and `status`, `map`, `activity`, `settings {...}`, `stop`, `shutdown` (immediate).
Events: `state`, `log`, `activity` (phase, headline, sub-line, progress), `head` (track, position, direction,
block address, a plain-language detail line, and during re-reads the run-up/region/run-out strip), `detail`
(e.g. "decoding the capture"), `results` (per-track survey lines, per-block re-read outcomes with bytes still
failing), `motion`, `pass`, `rest` (seconds left and why), `map`, `idle`. The server clears its busy flag before
it sends an action's reply, so the next action can be sent at once. If the last client disconnects while the tape is moving, the engine stops it.

## GUI (`qicrecover/gui`)
- **Wizard steps** (left): ✓ done, ▶ current, later steps locked until the current one is finished.
- **Wizard page** (below the map): "Step n of 6", what the step does, its main button, its result, and
  Back / Next (Next is highlighted when the step is done; on the re-read step it offers "Skip remaining
  re-reads" with a confirmation).
- **Activity panel** (beside the wizard page): phase badge, headline, live detail line, attempt strip, rest
  countdown, overall progress, results feed and session tally.
- **Tape map** (centre): tracks as rows, physical position as columns; each block coloured by state
  (unread, good, recovered by PLL/multipass, bad); damage regions outlined; live head
  cursor; hover for details; click a region to select it.
- **Details** (right): cartridge, block counts, selected region (blocks, still bad, re-read attempts against
  the wear budget, and how many times the tape has passed over it in total).
- **Log** (bottom): engine log and motion log.
- **STOP** (top right): always visible, always enabled.
- Launch: `python -m qicrecover.gui --sim` (starts an engine with the simulator) or `--real --serial /dev/ttyUSB0`.
