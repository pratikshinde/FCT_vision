# FCT Vision

Rule-based OpenCV service that watches the WLC board's LED sequence and gives the FCT
station an independent PASS / FAIL / FIXTURE_FAULT. **No machine learning**: fixed camera,
fixed lighting, fixed regions, HSV thresholds, stable-frame filtering.

## Setup (Windows, Python 3.11)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest        # 101 tests, no camera needed
```

## Try it without a camera

```powershell
.\.venv\Scripts\python.exe -m vision demo-video --out recordings/demo.mp4
.\.venv\Scripts\python.exe -m vision replay recordings/demo.mp4 --annotate recordings/demo_annotated.mp4
.\.venv\Scripts\python.exe -m vision lab --video recordings/demo.mp4
```

## Lab workflow with the real board

1. `cp -r variants/example variants/<board>` and edit `vision.json` (variant name, LED ids).
2. Mount the camera, fix exposure and white balance, light the board evenly.
3. Record clips: `python -m vision record --variant-dir variants/<board> --out recordings/all_off.mp4`
   (one clip per LED state, plus bad cases: covered LED, shifted board, room light on/off).
4. `python -m vision setup --variant-dir variants/<board>` (or `--video clip.mp4`): drag
   nothing - edit the rectangles in `vision.json` until each blue/white box sits on one
   LED, restart, then press **S** with all LEDs off to save `reference.png`.
5. `python -m vision observe --variant-dir variants/<board> --video clip.mp4` and read the
   bright-pixel counts on screen. Set each LED's `on_px` above its highest "off" count and
   below its lowest "on" count. If those overlap, fix lighting or the ROI, not the threshold.
6. `python -m vision replay clip.mp4 --variant-dir variants/<board>` prints each state change.
7. `python -m vision lab --variant-dir variants/<board>` then type:
   `begin`, `check` (all off), `check L1=green L2=green`, `trace_start`, `trace_end`.

## Serial protocol (ESP32 <-> this PC)

115200 8N1, UTF-8 JSON, one object per line, max 8192 bytes. See `vision/protocol.py`
and `vision/service.py`. Operations: `BEGIN`, `CHECK`, `TRACE_START`, `TRACE_END`.
Anything uncertain (timeout, bad frame, unknown colour, stale step) returns
`FIXTURE_FAULT`, never PASS. Every reply carries `vision_rev`, a SHA-256 of the config,
the reference image and the code. Run on the real link with `python -m vision serve --port COM5`.

## Layout

| Module | Role |
|---|---|
| `config.py` | Validated `vision.json` |
| `detect.py` | Per-frame observation: alignment, on/off, colour |
| `camera.py` | Frame buffer, stable observation, ordered traces, capture thread |
| `protocol.py` | Line framing and request validation |
| `service.py` | BEGIN / CHECK / TRACE handling, serial loop, revision hash |
| `evidence.py` | `results.jsonl` and failure images |
| `db.py` | SQLite board & test history (`data/fct.db`), CSV export, JSON import |
| `lab.py`, `sources.py`, `synth.py` | Hand-driven ESP32 side, video playback, synthetic frames |

## The WLC board (variants/wlc)

`variants/wlc/` holds the real board: all 15 fitted LEDs (LED1, LED9, LED17 have empty pads),
their positions, and `sequence.json`, the measured LED sequence (sump levels, flow chase,
tank levels, motor off). LEDs use `"mode": "core_ring"`: a lit LED is a white-hot core inside
a saturated coloured glow, which separates it from the pale package of an unlit LED on the
green board (plain brightness limits cannot, the board is too bright).

```powershell
python tools/build_wlc_variant.py "recordings/1_All sensors off.mp4"      # LED regions from the photo
python -m vision replay "recordings/2_Sump at 25% - s25.mp4" --variant-dir variants/wlc --timeline --json variants/wlc/clips/2.json
python tools/build_sequence.py                                              # rebuild sequence.json
```

Known limits: LED3 and LED20 sit about 17 px apart and cannot be separated reliably; the
limits were tuned on overexposed recordings, so lower the exposure for the final ones.

## The web app (what you run in the lab)

Double-click `start.bat` (or `python -m vision app --variant-dir variants/wlc_live`). The browser
opens http://localhost:8000. **No clicking while testing:** load and power the board, and the app
starts a run when it sees the start state, ticks off each stage as the board reaches it (fixed
order: sensors off, sump 25/50/100, water flow, tank 25/50/100 with motor off), judges the
water-flow chase, shows BOARD PASS / FAIL and saves `runs/<time>_<serial>.json`. Remove or power
off the board and it waits for the next one. The rules are in `vision/auto.py`. Failed stages keep
a picture in `vision_evidence/`. Add `--host 0.0.0.0` to open it from the phone's browser.

The board must sit where the boxes were fitted (use a jig or corner stops); there is no
automatic re-alignment yet.

Phone camera: Iriun Webcam, USB, screen on, phone fixed. If the board or phone moves, re-fit:

```powershell
python -m vision record --variant-dir variants/wlc_live --out recordings/fit.mp4 --seconds 4
python tools/build_wlc_variant.py recordings/fit.mp4 variants/wlc_live
```

`variants/wlc_live/vision.json` keeps the camera number, the mounting-hole match limit (0.65)
and the green colour limit (`core_ring.green_dg_max` 30) across re-fits. `sequence.json` lists
`ignore_in_stage_checks` (LED16 until its role is confirmed).

## React page and PCB data

The live page at http://localhost:8000/app/ is a React app (source in `ui/`, built copy in
`vision/web/app/`, so Node.js is not needed to run it). It shows the camera, the stage checklist,
the target PCB's own status lines (`docs/pcb_uart.md`) and where the PCB and the camera disagree
about an LED. The old page is still at `/`.

```powershell
python -m vision app --variant-dir variants/wlc_live --pcb fake   # simulated PCB data
python -m vision app --variant-dir variants/wlc_live --pcb COM7   # real UART, 115200 8N1
```

PCB data is display only; it does not change PASS / FAIL yet. The simulated board follows the
camera, so it proves nothing. With a real port, raw lines are logged to `data/pcb_<date>.log`, and
the PCB's own ID is used for history when none was typed.

After editing `ui/src`, rebuild with `npm install` then `npm run build` inside `ui/`.

## Board history and backup

Every finished run is saved to both `runs/<time>_<serial>.json` and the SQLite database
`data/fct.db` (override with `--db <path>`). Retests are always appended as new runs; history is
never overwritten or deleted.

- **History page:** click **History** on the live page (or open `http://localhost:8000/history`)
  to search by board ID, filter by `PASS` / `FAIL` / `INCOMPLETE`, inspect every stage and its
  evidence picture, view all boards with their latest verdict, pre-register board IDs (one per
  line), or download a spreadsheet with **Export CSV**.
- **Board IDs:** type or scan a board ID before or during a test. If a board finishes without an
  ID, typing or scanning the ID immediately after attaches it to that run (only if it has no ID
  yet). The ID box clears automatically before the next board, and **Reset / new board** also
  clears it.
- **Import older JSON runs:** safe to run more than once (already-imported files are skipped):

```powershell
.\.venv\Scripts\python.exe -m vision import-runs --runs runs --db data/fct.db
```

- **Backup:** close the web app first, then copy both `data/fct.db` and the `vision_evidence/`
  folder to your backup drive. To restore, put those two back before starting the app again.
