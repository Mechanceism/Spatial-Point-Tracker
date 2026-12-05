# Browser UI (design, for approval)

Today every tool is its own command: it opens the cameras (and the phone link), runs
one OpenCV window, and closes everything when it ends. Moving from map-probe to pivot
to digitize means windows and cameras opening and closing, the phone restarting its
camera, and the board screen being re-shown.

The UI replaces that with **one long-running program** that keeps the cameras, the
phone link and the board screen open, and **a page in the browser** to watch and
drive it. The commands stay for scripting and tests.

## What it looks like

```
+------------------------------------------------------------------------------+
| SPT   Cameras: [x] NexiGo 16 fps  [x] Phone main 10/s  [ ] UC40M   [+ add]    |
|       Phone: 0.12, 34.1 C, headroom 0.62, battery 81 % -0.4 W, PC mode       |
|       Board screen: Kamvas (monitor 3)  layout [touch v]   [show] [hide]      |
+---------------------------------------+--------------------------------------+
|                                       |  Job: ( ) Preview                    |
|     live view, camera 1               |       ( ) Calibrate camera           |
|     (detections, tip, pivot drawn)    |       ( ) Map probe                  |
|                                       |       (o) Pivot                      |
+---------------------------------------+       ( ) Digitize                   |
|                                       |       ( ) Measure (test)             |
|     live view, camera 2               |  -----------------------------------  |
|                                       |  Pivot: hex30.map.json  [Start]      |
|                                       |  samples 412/60  tilt 27/25 deg      |
+---------------------------------------+  residual 0.79 mm   BALL LIFTED      |
| > keep tilting around the tip: left, right, forward, back                    |
| log: 14:02 pivot saved: tip (-0.16, -0.63, 80.01) mm ...                     |
+------------------------------------------------------------------------------+
```

- **Top bar:** which cameras are open (and their real frame rate), the phone's
  temperature, headroom, battery and power, and the board screen.
- **Live views:** one per open camera, with the current job's drawings on top (what the
  OpenCV windows draw now). Click a view to make it large.
- **Job panel:** pick a job, set its options (the same ones the commands take), start,
  watch its numbers, save or cancel. The hint line says what to do next; beeps stay.
- **Log:** results and file paths, as the commands print them now.

## How it is built

- **Python standard library only** for the server (`http.server` with threads): no new
  dependencies. It listens on `127.0.0.1` only, so nothing outside this PC can reach
  it. `python -m spt ui` starts it and opens the page.
- **Live video:** each camera view is an MJPEG stream (`/video/<camera>`), already
  drawn on, at a reduced size (e.g. 960 px wide, ~15 fps): the browser shows it with a
  plain `<img>`, lag one frame.
- **Status:** one Server-Sent Events stream (`/events`) pushes the job's numbers, the
  phone status and log lines several times a second.
- **Commands:** small JSON POSTs (`/api/camera/open`, `/api/job/start`, ...).
- **Page:** one HTML file with plain JavaScript and CSS, served by the same program
  (no build step, no Node).

Inside, the program has three parts:

1. **Camera hub:** opens webcams (`LiveCamera`) and phone lenses (`PhoneCamera`) on
   request and keeps them open; one reader thread per camera keeps its newest frame.
2. **Jobs:** one class per tool with the same shape: `start(options)`, `on_frame(camera,
   frame)` -> drawing + numbers, `finish()` -> saved files. They wrap the existing
   session classes (`GuidedCalibrator`, `ProbeMapSession`, `DigitizeSession`,
   `LiveMeasureSession`); pivot first gets its own `PivotSession` (it is a loop in the
   command today), which the `pivot` command then uses too.
3. **Board screen:** a fullscreen window on the chosen monitor that stays open; the
   page switches its layout (calibrate, measure, touch, ...) without reopening it.

The results are the same files the commands write (calibrations, maps, probe tips,
points, raw observations), in the same places.

## Order of work

1. **Base:** the program, the page, camera hub with live views, phone status, board
   screen control, Preview job (detections drawn).
2. **Probe jobs:** `PivotSession` (shared with the command), then Pivot, Map probe and
   Digitize in the UI.
3. **Camera jobs:** Calibrate camera (guided), Measure (live / several cameras).
4. **Later:** settings remembered between runs, point lists and projects, the seat-plate
   test.

Each step: tests for the logic (jobs are driven with synthetic frames, as the session
tests do now), docs, commit.

## Decisions to confirm

- Standard library server (no new dependencies) rather than a web framework
  (FastAPI/Flask): simpler to install, enough for one user on this PC.
- Localhost only; no login.
- The commands stay; the UI is another way to run the same code.
