# Spatial-Point-Tracker

Capture 3D points on real objects with a camera, printed fiducial markers and a touch
probe, for use in other software (suspension hardpoints, vehicle body lines, CAD).

Progress and next steps: [GOALS.md](GOALS.md).

Target accuracy is 1-2 mm. Markers are the measurement source; phone AR and the IMU
only help in between. See [docs/PLAN.md](docs/PLAN.md) for the design decisions and
phases.

## Status

**Phase 0, feasibility.** Python tools to print or display boards, calibrate a camera
and measure how well a target board can be located relative to a reference board. How
to run the test: [docs/PHASE0.md](docs/PHASE0.md).

First result (Samsung S23, boards on a flat screen, 29 photos): the mean is within
0.16 mm of the exact truth. A single photo is about 1.2 mm RMS, mostly in depth,
and averaging views removes that. Details: [results](docs/PHASE0.md#results-s23--kamvas-pro-13-2026-11-27).

**Phase 1, live capture (in progress).** Cameras by name and a live preview with
board detection: [docs/CAMERAS.md](docs/CAMERAS.md). Next: guided live calibration.

## Quick start

```
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m pytest

python -m spt make-boards
python -m spt calibrate captures/calib --square-mm 29.97
python -m spt measure captures/measure --ref-square-mm 29.97 --tgt-square-mm 24.98 --known-mm 301.5
```

Live cameras:

```
python -m spt cameras --test
python -m spt preview --camera nexigo
```

Browser UI (in progress): cameras, phone status, the board screen and the jobs in one
page that stays open, instead of a window per command ([docs/UI.md](docs/UI.md)):

```
python -m spt ui
```

No printer? Show the boards on a flat monitor (`python -m spt show ...`). The true
position is then known exactly; see [docs/PHASE0.md](docs/PHASE0.md#2a-or-show-the-boards-on-a-flat-screen-no-printer).

## Layout

| Path | Contents |
|---|---|
| `spt/boards.py` | Board definitions and exact geometry |
| `spt/pdf.py`, `spt/printable.py` | Vector PDF of the printable boards |
| `spt/detect.py` | Photo loading and ChArUco detection |
| `spt/calibration.py` | Camera calibration and its JSON file |
| `spt/pose.py` | Board pose and rigid transforms |
| `spt/measure.py` | Phase 0 measurement and statistics |
| `spt/display.py` | Boards shown full screen on a monitor, with exact truth |
| `spt/cameras.py` | Camera listing by name, modes, low-latency live capture |
| `spt/guided.py` | Guided live calibration logic |
| `spt/live_measure.py` | Live measurement test logic |
| `spt/probe.py`, `spt/pivot.py`, `spt/pivot_session.py` | Probe files (board or marker map + tip), probe tracking, pivot calibration and the live pivot ([docs/PROBE.md](docs/PROBE.md)) |
| `spt/refmap.py` | Reference maps: printed boards and loose markers measured into the reference board's frame ([docs/REFERENCE_MAP.md](docs/REFERENCE_MAP.md)) |
| `spt/project.py` | Projects: point lists (CSV), captures, 3-point coordinate frame, export ([docs/PROJECTS.md](docs/PROJECTS.md)) |
| `spt/ui/` | Browser UI: server, camera hub, jobs, board screen, page ([docs/UI.md](docs/UI.md)) |
| `spt/cli.py` | `python -m spt ...` commands |
| `tests/` | Synthetic-image end-to-end tests |

Photos go in `captures/` and results in `output/`. Both are ignored by git.

## Where files go

Everything the tools write is under `output/` (not in git):

```
output/
  calibrations/   <camera>.calib.json   (old/ = superseded)
  scenes/         scene_<layout>.json   boards shown on a screen = exact truth
  probes/         probe definitions: *.probe.json, *.prism.json, *.map.json
  reference_maps/ <name>.refmap.json: printed pieces measured together (+ _views.json)
  print/          print_all_letter.pdf, boards/, markers/, templates/
  measurements/   measure/, measure_live/, measure_multi/, points/, pivot/
  ui/             settings.json   what the browser UI remembers
  projects/       <name>/project.json   point list, captures, 3-point frame; exports and digitize logs
  phone/          reports/, snapshots/, streams/, logs/
  debug/          detection overlays
```

Raw camera frames from calibrations and tests go to `captures/`. The folders are
defined in `spt/paths.py`.
