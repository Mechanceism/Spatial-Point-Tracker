# Goals

Spatial Point Tracker captures 3D points on real objects with cameras, fiducial
markers and a touch probe: first suspension hardpoints, later vehicle body lines and
the scaling and alignment of 3D scans. **Target: 1-2 mm per point.** The project is
standalone; other programs (including Suspension-Calculator) take its output.

Design decisions: [docs/PLAN.md](docs/PLAN.md). Phase 0: [docs/PHASE0.md](docs/PHASE0.md).
Cameras: [docs/CAMERAS.md](docs/CAMERAS.md). Probes: [docs/PROBE.md](docs/PROBE.md). Phone: [docs/PHONE.md](docs/PHONE.md).

## Current status and handoff (2026-12-05)

- **main** has probe-marker-map merged: `pivot` and `digitize` take a probe marker map
  (`*.map.json`), ball tips, ball-lifted guard, several cameras in one pivot.
- Branch **`phone-heat`** (pushed, not merged): `phone-heat` test command; SPT Camera
  0.12 (camera frame rate matched to detection, tracking box around known markers with
  a full scan every 1 s, PC-mode dimming, battery current reporting). **0.12 installed
  2026-12-05** (heat test on it not run yet); baseline on 0.10 measured (`output\phone\heat\heat_20261205_145201_app0.10.csv`,
  ended when the battery died: the PC's USB port gives less than the phone uses).
- Branch **`ui`** (from phone-heat, pushed, not merged): browser UI steps 1-3,
  `python -m spt ui` (camera hub, live views, phone status, board screen; jobs Preview,
  Pivot, Map probe, Digitize, Calibrate camera, Measure), settings remembered, projects
  (docs/PROJECTS.md); docs/UI.md. Since then (2026-12-05): reference maps with learned
  pieces, removal / add back, groups (a printed sheet as one piece), a changeable
  origin, pieces that disagree left out and an ERROR when one moved
  (docs/REFERENCE_MAP.md); Calibrate on screen (docs/CAMERAS.md, **not tested end to
  end yet**). 213 tests, all passing (`.venv\Scripts\python -m pytest`).
- **hex30 built** by the user: template printed and checked at exactly 100 mm, glued,
  rigid wand with a **10 mm ball** (radius 5) on the axis.
- **hex30 mapped** with the NexiGo (`output\probes\hex30.map.json`): 35 views,
  1.08 px with the design layout -> 0.44 px measured, markers 0.55-1.18 mm off the
  design; face 0 (IDs 60/61) fits worst (0.62-0.64 px), fewest views.
- **Ball tip pivoted and confirmed.** Two-camera pivot (NexiGo + phone main, saved):
  tip (-0.16, -0.63, +80.01) mm, residual 0.77 mm. **Calipers agree: ball centre
  80.0 mm** from the prism centre (55.0 mm TOP face to ball far side, 50.0 to its
  centre; prism and template within 0.04 mm of design). Each camera alone was ~0.8 mm
  off in length, in opposite directions (NexiGo 80.81, phone 79.21): pivot with two
  cameras. The tip is at the prism's TOP end (template wrapped the other way;
  harmless). The printed ball is oval (9.6-10.15 mm): a steel bearing ball would fix it.
- Printed reference / target boards and loose markers (`output\print\print_all_letter.pdf`):
  **all printed (user, 2026-12-05)**; scale not measured yet. Only one reference board is
  used at a time (multi-board reference maps: Phase 2 checklist, not built). The board
  screen's reference board has the same IDs (0-16) as the printed one: never both in view.
- **Phone (S23, SPT Camera 0.12 installed 2026-12-05):** see docs/PHONE.md. 0.11+
  reads DICT_5X5_250 (loose markers 100+ too). USB debugging is still on: when phone work
  pauses for a while, uninstall the app, turn USB debugging off, revoke
  authorisations, turn Auto Blocker back on.
- **Fusion:** phone + NexiGo ~40° apart beat both cameras when neither is biased
  (0.18 mm, depth 0.08); the Kamvas cover glass biases a camera viewing at an angle.
  Confirm with printed boards.
- The NexiGo offers only YUY2/NV12 1080p (16.5 fps); calibration still valid.

### Next session

0. UI: Preview, Pivot, Digitize and Measure tried on hardware (work); Map probe,
   Calibrate camera and projects not yet (smoothing 8 frames, wand fit 2 px, auto-capture off by default
   + toggle, board auto per job, NaN guard: a NaN capture froze the page. Test 1 points moved with the camera: board screen
   measure layout is 24.48 mm squares, Digitize assumed 30 mm; now automatic. Add point = record
   where the tip is now; without the board the point waits in camera coordinates and joins
   when the board is back (camera check); point list: confidence, ✕, double-click to edit
   name / x / y / z, Delete selected. Test 1 P2-P11 are test points (user: no repair). Flickers (user idea): a pose missed
   up to 0.5 s is held on the view, and the gap's frames are filled in with the board's
   pose interpolated once it is back (frames CSV `board` column). Digitize "measure from: the camera" + live tip xyz
   without the board (user chose both); resizable panes, views fit; points in Preview;
   first try showed no points: no reference board was in view; jobs grouped with descriptions; Digitize overlay
   of the tip and points with eye toggles; first project try: fixed no-car wording, no
   mirroring, Preview always on, no name prompts, reference coordinates shown). Seat-plate test parked (user, 2026-12-05). Heat: 0.12 is installed; run `phone-heat` with defaults, then `--no-roi --camera-fps 30`.
1. Touch test on the Kamvas with the ball (2026-12-05) is **not valid** (the ball slides
   on the glass; docs/PROBE.md). The seat-plate test that replaces it is parked for
   later (Phase 2 checklist).
2. Optional: steel 10 mm bearing ball in a printed cup, then pivot again with two cameras.
3. Phone: USB debugging is on, Auto Blocker off (2026-12-05). When phone work pauses
   for a while: uninstall the app, USB debugging off, revoke authorisations, Auto
   Blocker back on.

## Phase 0: feasibility (done)

- [x] Printable ChArUco reference and target boards (vector PDF, scale checks)
- [x] Camera calibration from photos (coverage map, per-view errors, outlier drop)
- [x] Measurement test: target corner in the reference frame, repeatability and accuracy
- [x] Boards on a flat screen instead of paper, with exact truth (`show`, `--scene`)
- [x] S23 + Kamvas: mean of 29 photos within 0.16 mm of truth, single photo 1.16 mm
- [x] Lessons: frame coverage is critical; depth (z) is the weak direction; keep
      tilts moderate within the depth of field

## Phase 1: live capture (done)

- [x] `cameras` (names, modes, real fps) and `preview` (live detection, lag, sharpness)
- [x] Fix: DirectShow needs the format set after size/fps (UC40M 1 -> 20 fps at 4K)
- [x] Guided live calibration (`calibrate-live`): auto-capture when still, sharp and new
- [x] NexiGo calibrated: RMS 0.18 px, coverage 85 %
- [x] Live measurement test (`measure-live`): 0.27 mm per capture, 0.16 mm over 3 views
- [x] Phone-screen probe board, scale (`probe-image`, `probe-scale --ppi`)
- [x] Pivot calibration (`pivot`) with raw samples saved; tip rescales with the board
- [x] Digitizer (`digitize`): tip in the reference frame, hold-still capture, undo,
      save as you go, touch targets (`show --layout touch`)
- [x] Touch test: 1.55 mm raw; constant +1.45 mm x offset (likely duct-tape flex on
      the pencil), 0.52 mm with it removed

## Phase 2: probes, marker maps, more cameras (in progress)

- [x] Probe size simulation (`scripts/probe_size_sim.py`), including S23 4K / 1080p
- [x] Prism designs: `hex30` (6 x 30 x 60 mm, IDs 60-71, small work) and `hex60`
      (6 x 60 x 120 mm, IDs 72-83, body lines, needs 4K)
- [x] Folding templates (`prism-template`) + nominal geometry (`.prism.json`)
- [x] **User:** hex30 printed, template glued (100 mm bar exact), rigid wand with a
      10 mm ball on the axis (hex60 not yet)
- [ ] **User:** printed (non-emissive) reference boards (print shop / library laser printer)
- [x] **Marker maps:** measure the real layout of rigid marker sets from images
      (bundle adjustment, `spt/markermap.py`), starting from nominal geometry;
      simulation: glue errors 0.6-0.8 mm -> 0.01 mm, tip 2 mm -> 0.08 mm per frame
  - [x] `map-probe`: collect views of a prism probe (still, two+ faces, new angle,
        face / neighbour coverage), refine, save the map
  - [x] Run `map-probe` on the printed hex30 (0.44 px, markers 0.55-1.18 mm off design)
  - [x] Pivot the printed hex30's ball tip: two cameras, 0.77 mm RMS, length 80.01 mm =
        calipers 80.0 mm
  - [x] Loose marker sheets (`marker-sheets`): 165-25 mm, DICT_5X5_250 IDs 100-177
  - [x] Multi-board reference maps (docs/REFERENCE_MAP.md, 2026-12-05): printed boards +
        loose markers linked by agreeing views into the reference board's frame, bundle
        adjusted; Map reference job; Digitize / Preview measure from any mapped pieces
  - [x] Learn pieces while digitizing (user asked 2026-12-05): a printed piece seen with the
        reference joins it; saved as a map, adjusted at Finish; board screen: markers only
  - [ ] Map reference / learning on the real printed pieces (not tried on hardware yet)
  - [ ] Re-solve a map without losing points already measured from it
- [x] Poses from any visible markers of a marker map (`markermap.locate`)
- [x] pivot / digitize using a probe marker map instead of the phone-screen board
      (`--probe <design>.map.json`; tip in the map file; raw pivot detections saved)
- [ ] **Seat-plate accuracy test (later, user's call 2026-12-05):** replaces the touch
      test for ball tips (a ball slides on the Kamvas glass; that run was not valid).
      A 3D-printed plate with 90° countersinks for the 10 mm ball at known spacing
      (e.g. a 150 x 100 mm grid + centre seat), next to a paper reference board on a
      flat surface (no glass, not emissive). Tests: (1) repeatability in one seat at
      many leans, no truth needed; (2) seat-to-seat distances vs design / calipers.
      To build: plate STL generator, `digitize --seats` report, tests.
- [ ] Automatic per-camera "max range" and expected error from calibration + probe design

## Phone as a smart camera

- [x] Android tooling: command-line JDK 17 + SDK + adb, no Android Studio ([docs/PHONE.md](docs/PHONE.md))
- [x] Test app `android/` (SPT Camera): lens report + multi-lens stream test, temperature watchdog, CAMERA permission only
- [x] Run the test app on the S23 and record the results
- [x] S23 test app: lenses identified (2 ultrawide, 5 main, 6 telephoto 3x); all
      1/2/3-lens combinations stream at 30 fps at 1080p and 4K, battery +1.8 °C max
      ([docs/PHONE.md](docs/PHONE.md#s23-results-2026-11-27-spt-camera-02))
- [x] Findings: ultrawide stream is corrected and cropped to ~84° (no off switch); the
      tele's largest stream is 2560x1440 (1920x1440 when asked for 4K); lens
      timestamps are identical, so true exposure sync is unverified
- [x] Mixed-size session: main 4K + tele 2560x1440 kills the camera device; use all-4K
      (tele delivers 1920x1440)
- [x] Focus: per-lens manual focus and lock work (0 D is ignored: use 0.01 D)
- [x] Live view with on-phone detection (OpenCV 5.1.0, same as the PC), all lenses
- [x] PC link over USB (`adb forward` to a local socket, no network permission):
      `python -m spt phone`, `spt/phone.py`
- [x] Detection load: ArUco3 + 10 fps cap (15-45 ms per 4K frame); still warms slowly
- [x] Heat: PC picks the lenses (one lens levels off), 2 fps search rate for lenses
      that see nothing
- [x] Phone as a camera source for calibrate-live / measure-live / pivot / digitize
      (`--camera phone:main`); focus locked on the board and stored in the calibration
- [x] Main lens calibrated through the phone: 0.244 px RMS at 4K, 100 % coverage
- [x] Live measurement test with the phone, hand-held: 0.39 mm per frame, 0.31 mm per
      capture (NexiGo fixed: 0.48 / 0.27); x/y 0.03-0.04 mm, z dominates
- [x] Zoom 0.6 for the full ultrawide view (zoom 1.0 crops it to 72°); calibrations
      record zoom and session lenses
- [x] Ultrawide (0.245 px, rational model) and tele (0.273 px) calibrated
- [x] Several lenses at once (`measure-multi`): fused 0.32 vs main 0.55 / tele 0.41 in
      one run, but 0.63 vs main 0.30 in the next: the tele's partial-board bias and
      shared viewpoint limit co-located fusion. Use the right lens per distance.
- [ ] Digitize with the phone (needs the printed probe; the S23 can't be camera and probe)
- [x] Native Android app: detects markers on the phone and sends corners (raw
      observations) to the PC; the PC stays the hub
- [ ] Per-lens calibration through the same video pipeline; stabilisation off,
      focus locked, explicit physical lens (no auto lens switching)
- [ ] Telephoto for long range (hex30 for body lines at 3-4 m?), ultrawide to keep
      reference markers in view

## Later

- [x] Two devices fused (`measure-multi` with phone + webcam calibrations): per-camera 3D
      uncertainty from the board fits, inverse-covariance fusion (simulation: 3x better
      than the best camera at 40° apart)
- [x] Real two-device result (phone + NexiGo ~40° apart, Kamvas): fused 0.18 mm vs
      phone 0.27 / NexiGo 0.37 on joint captures; depth 0.18-0.25 -> 0.08 mm
- [ ] Confirm with printed boards (no cover glass) and more joint captures
- [ ] Fusion weights that include systematic error per camera (now a fixed 0.25 mm floor)
- [x] Project file: named points, point lists from other programs (CSV, docs/PROJECTS.md),
      3-point coordinate frame; capture by name in the UI's Digitize
- [x] Derived points: midpoint, circle fit (hole rim, or a point turning about a pin), sphere fit
      (ball joints); they follow their points (spt/fits.py, docs/UI.md)
- [x] More derive tools (user asked 2026-12-06): circle axis, axis through points, plane (3+),
      intersection of two lines, projection onto a plane; "keep the points used" off folds them in;
      "Touch with the wand" feeds a tool from touches in Digitize, keeping only its point
- [ ] Planes as a group type (user: flat vs 3D curved surfaces; needs more thought)
- [ ] Paused requests (user, 2026-12-06):
  - [x] A flat plane: an optional bounding box set by points, so it is constrained (right-click
        the plane: box from its own or the selected points; projections held inside it)
  - [x] Undo / redo tree: jump to a past point in the history (History window; branches kept)
  - [x] The S23 phone board in the Boards window: make a board (4 x 8, IDs 40-55), help, and
        its phone-screen picture (output/probes/*.png) as a download
- [ ] Re-reference points (user idea, 2026-12-05): move the selected or all points by
      touching a chosen point's new location with the wand
- [ ] Exports: CSV (done for points), OBJ (Blender), Fusion 360; explicit axes and units
- [ ] Body lines: traced chains of points; surfaces are built in CAD, not here
  - [x] Line groups (user asked, 2026-12-06): a group's points joined in the list's order,
        direct or a spline with a tangent size per point; drawn on the views (spt/lines.py)
  - [ ] Lines in the exports (CSV of the sampled curve, OBJ / Fusion 360)
- [ ] Scan alignment: scale / align imported 3D scans to probed points (similarity
      transform, or scaled ICP from surface touches), with leftover-error report
- [x] Browser UI talking to the Python service (docs/UI.md: every live tool as a job,
      settings remembered, projects)
- [ ] Ball tip support (radius offset along the surface normal); done so far: tip
      type recorded at pivot, touch-test targets compared with the ball centre

## Ideas (not decided)

- Phone tracked by a camera while the phone tracks the wand (a chain): likely worse
  than every camera seeing the reference markers directly, because errors multiply
  along a chain.
- A handheld (moving) camera works if every frame shows both the reference markers
  and the probe.
- Bigger reference boards for long range; 80 mm hex faces would reach ~3.5 m with a 4K camera.
- A standalone phone-only mode (phone + wand + reference markers, no PC).
- iOS app later.

## Non-goals

A digitizer, not a scanner: every point comes from the probe tip touching something.
No photogrammetry, depth meshes or dense point clouds. Dense scans are imported and
aligned, not made here.
