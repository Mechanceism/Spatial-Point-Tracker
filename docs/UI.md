# Browser UI

Status: **steps 1-3 done**: base, Preview, Pivot, Map probe, Digitize, Calibrate camera,
Measure. **Step 4**: settings remembered and projects done; the seat-plate test stays parked.

## Using it

```
python -m spt ui              # opens the page in the browser
python -m spt ui --no-browser # only prints the link
```

The link carries this run's key (`http://127.0.0.1:8770/?key=...`); the page turns
it into a cookie and drops it from the address bar. A new run makes a new key: open
the new link. Quit on the page (or Ctrl+C in the terminal) closes the cameras and the
board screen.

- **The menu bar** (top, like other programs): **File** (New project, Open project,
  Close project, Import / Export points (CSV), Reopen cameras, Quit), **Undo / Redo**,
  the windows **Cameras**, **Boards** and **Calibrations**, the main jobs **Preview** and
  **Digitize**, and **Layout**.
- **Panes:** the Settings pane on the left (the chosen job's settings, Start / Save /
  Stop, its numbers, what is drawn on the views), the camera views in the middle, the
  Project pane on the right (full height), the console (log) at the bottom with the
  hint line above it. **Layout** shows or hides Settings, Project and Console (the hint
  line always shows); *Reset sizes and panes* puts everything back. Drag the bars
  between panes to resize (double-click a bar to reset); sizes, panes and window places
  are kept in the browser. The camera views always fit their area (no scrolling): the
  number of columns is picked so the pictures are as large as possible; click a view to
  show it alone, again to go back.
- **Windows** (Cameras, Boards, Calibrations) float over the page without stopping it:
  the views stay live behind them. Drag one by its title; the button or the x closes it.
- **Cameras:** the open cameras (calibrated or preview only, fps, x closes one) and
  **Open**: pick a calibration (opens its camera with it: webcam or phone lens) or a
  camera without calibration (preview only). The **phone is one of the cameras**
  ("Phone, main lens" etc.): it takes a few seconds (the app's Live screen must be
  open, `adb forward` as in [PHONE.md](PHONE.md)); one phone lens at a time for now.
  Its status (app version, temperature, thermal state, battery) shows in its row, and
  its temperature and thermal state on its view's caption (orange / red when hot).
- **Boards:**
  - **Board screens:** monitor, layout and the screen's size (filled in from the last
    scene shown on that monitor): its **pixel pitch** (mm), its **diagonal** (inches) or
    its **ppi**; type any one and the other two follow from the monitor's resolution, **Show on this monitor** / **Hide all**. **One board screen
    per monitor, several at once** (e.g. one per display): each monitor has its own
    full-screen window, always in front of other applications' windows (Hide it to use
    that monitor), listed with its layout, size check and its own **Hide**; showing
    another layout on a monitor replaces that monitor's. Two screens may show the same
    board (the same markers): fine while each camera sees only one of them (a camera
    seeing both is confused); the log warns and the screen's row says so. The jobs
    (automatic reference board, Measure, Calibrate on screen) use the screen showing the
    reference board (the latest shown, if several); a job's reference board setting can
    pick another screen's scene. Each layout shown is saved as
    `output/scenes/scene_<layout>.json` like `show`; the same layout on a second monitor
    (another size) as `scene_<layout>_monitor<N>.json`. If Windows scales a
    window, its line turns red: the boards are not the size the scene file says. (A
    window is made on its own monitor: one moved between monitors kept the first
    monitor's size, 1920 x 1080 on a 2560 x 1080 screen; fixed.)
  - **Curve radius** (per monitor, kept; 0 = flat): its boards are shown and measured
    bent; see *Curved monitors* below.
  - **Board or marker? Reference or target?** (fold-out): a **board** is a chessboard
    with a marker in each white square (ChArUco): many corners at known spacing, an exact
    pose from one view, can't flip; a **marker** is one ArUco square (4 corners), cheap
    and placed anywhere, but one alone can flip. The **reference board** is the origin
    (the points' frame); the **target board** is the second board (the known point in
    the accuracy test, one more piece in a map).
  - **Print: download:** the files in `output/print`, in groups that say what they are:
    the **preset** prints (as supplied: `print_all_letter.pdf` holds both boards and the
    loose markers 100-177 only, the boards, the loose markers and their sizes, the wand
    templates) and **made here** (boards of another size; new boards and markers are
    sets, listed above it).
  - **Your boards and markers (sets):** each new board or marker sheet made here is a
    set (its PDF and `.set.json`, both to download). Digitize and reference maps use a
    set only while it is **included**; none is when SPT starts, except the open
    project's: **a project keeps the sets included while it is open** and opening it
    includes exactly those. **include** / **leave
    out** on its row, or pick a recent one (the list, or **File, Include a set**).
    Two sets with the same IDs can't be included together (an error names the IDs).
    **renumber** makes a set again on IDs free now (print it again). **Import set...**
    (or **File, Import board / marker set (JSON)**) brings a kept `.set.json` back and
    includes it if its IDs are free. Details: REFERENCE_MAP.md, Sets.
  - **Print: make a board:** the reference (7 x 5, IDs 0-16), target (5 x 4, IDs
    20-29) or **S23 phone wand board** (4 x 8, IDs 40-55; its picture for the phone's
    screen is under **Print: download**, "Phone screens") with another square size, or a **new board** of your own **columns x
    rows** of squares, square size and marker size (default 72 % of the square; half to
    85 %), on letter, A4, tabloid or A3. A line says its size, its markers and IDs, and
    whether it fits the paper with its scale bars; too big, it says what fits (the
    largest square for that grid; with that square, the most columns or rows) and Make
    is off. A reference or target board has the **same marker IDs** as the printed one:
    use one of them at a time and give its square size in the job's settings (reference
    square); reference maps assume the printed 30 mm board. A **new board** gets new IDs
    (free ones from the same pool as new loose markers, up to 249) and is a set,
    included at once, so Digitize learns it as a reference piece like the target board.
  - **Print: make loose markers:** sizes (mm, one page or more each), paper. They get
    IDs no included set uses (the dictionary ends at 249) and are a set, included at
    once, so reference maps and Digitize learn them like the printed ones.
  - New files go to `output/print/custom/` and show in the download list.
- **Calibrations:** the jobs done now and then, in groups, each with what it is for:
  **Camera calibration** (Calibrate camera, Calibrate on screen), **Wand calibration**
  (Map probe, Pivot, then Measure (test), the check), **Reference map** (Map
  reference). Picking one opens its settings in the Settings pane, with Start.
- **Preview / Digitize** on the menu bar pick those jobs the same way (a green dot: it
  is running).
- **Which job runs** is always shown: the dot on the menu bar (or "Calibrations: <job>
  running"), a "running" badge in the Calibrations window and a line at the top of the
  settings ("Digitize is running", or "Preview is running (the live view). Start runs
  Digitize instead."). Start names the job it starts; Save and Stop name the job they
  end (Digitize's Save is **Finish**: its points are saved as they come). Preview can't
  be stopped: it is what runs when nothing else does. While a job runs its settings
  form is hidden, so its numbers (tip x y z, points) show.
- **Points on the views** (Preview and Digitize draw the project's points): **click a
  point** on a camera view and it acts as a click on its row in the point list: the
  point is selected and the current one (yellow on the views), its row is lit and
  scrolled into sight. **Ctrl+click** (a point on a view or a row) adds it to the selection or takes it
  out; **Shift+click** selects every point in the list between the last one clicked and
  this one. Selected points are drawn pink on the views and their rows are tinted; the
  list's **Delete** removes them all (one Undo brings them back). **Right-click a point**
  for its menu: its coordinates (mm, the project's frame), its confidence, **Hide** (the
  eye in the list shows it again) and **Delete** (Undo brings it back). The pointer turns
  to a hand over a point. A plain click away from the points (on a view, or an empty
  part of the panes) deselects: no point selected or current (yellow); on a view with
  nothing selected, a click shows that view alone (again: all views).
- **Derived points:** select points, pick a tool under the list, then **Derive from
  selected** (or right-click a selected point). The points are used in the list's order.
  - **midpoint** (2 or more: the middle of two, the centroid of more; a pin's centre from
    its two ends);
  - **circle centre** (3 or more: a hole's rim, or one spot of a part turning about a pin,
    touched in three or more positions);
  - **sphere centre** (4 or more: a ball joint);
  - **circle axis** (3 or more, like a circle): the centre and a point 50 mm along the
    circle's axis (the pin the part turns about; right hand, in the points' order), as a
    direct line group "axis N";
  - **axis through points** (2 or more: a pin's two ends; more: the best-fit line): its
    two ends 20 mm past the first and last points and the middle, as a direct line group;
  - **plane** (3 or more): the centre of the points; its normal (right hand, in the
    points' order) and how far they are off it are in its confidence. (Planes as a kind of
    group, flat or curved, are planned separately.) A plane goes on forever unless it has a
    **box**: right-click the plane point, **Box: its own points** (the points it was fitted
    to) or **Box: the N selected** (select 3 or more other points first); the box is the
    smallest rectangle on the plane around those points (projected onto it), drawn as an
    outline on the views, and follows them like the plane does. **Remove the box** takes it
    off. A plane made without keeping its points gets its box from where they were.
  - **intersection** (4: the first two in the list are one line, the last two the other):
    where the lines cross; in 3D they rarely meet exactly, so it is the middle of where
    they come closest, and it says how far apart they pass and the angle between them;
  - **projection onto a plane** (one plane point and the points to put on it): each point
    moved straight onto the plane, "<point> on <plane>", and how far off it was. With a
    box, a point that lands outside it is held at the box's edge, and it says how far over
    it was.

  New points are named "mid 1", "circle 1", "axis 1 ...", "plane 1", "cross 1" (rename
  them), in italics with a violet dot, after their points. **Keep the points used**
  (ticked): they have no captures and **follow their points** (re-capture or move one and
  they move); they can't be typed in; a point they are made from deleted, they say so
  (Undo brings it back). **Unticked:** the points used leave the list and the new points
  stay where they are made (the positions used are kept inside them, in project.json); they
  can be moved like measured points. Refused when another point is made from the points
  used, or they are the 3-point frame's. Points in a line make no circle or plane, in a
  plane no sphere; parallel lines don't cross (refused).
  **Touch with the wand…** (Digitize running, the reference board in view; any tool but
  projection): pick the tool, press it, then touch the spots one by one (Add point, or
  hold still with auto-capture). Each touch shows as a point ("circle touch 1", ...); the
  panel counts them, **Undo touch** drops the last, **Make point** makes the derived
  point and the touches leave the list (as with "keep the points used" unticked),
  **Cancel** drops them. Stopping Digitize first leaves the touches as plain points.
- **Groups of points** (for working in one area): select points (Ctrl / Shift click), then
  **Group selected** (the buttons under the list, or right-click one of them): they become
  "group 1" (2, ...), listed together under the group's row. That row is in the points'
  columns: its **tick box** and **eye** act on all its points, x / y / z are the **centre**
  of its points (those with a place), the confidence is their **average** tip scatter
  (measured points only; typed / derived when it has none). Its **arrow** folds the group
  shut or open (kept in the browser; a point clicked on a view opens its group); a line
  separates the group from points in no group after it. **Double-click the group's name**
  to rename it; **click its row** to select its points (Ctrl+click adds them to the
  selection). While it is open, the row under it has what the group is (group / line),
  **move** and **ungroup** (takes them out; they stay where they are). Each point in a
  group is still edited on its own (rename, type a coordinate, re-capture, delete).
  **move** (on the group's row; or **Move selected** for any selection) moves the points
  as one piece, three ways:
  - **shift / turn:** turned by an angle about x, y or z through their centre, then
    shifted by x, y, z mm (the project's frame);
  - **from → to:** shifted so that "from" lands on "to", each a point of the project or
    a location typed in (e.g. from one of the group's points to where it should be);
  - **with the wand** (Digitize running): **Grab**, move the wand, and the points follow
    it on the views; **Drop here** leaves them there, **Cancel** puts them back. *Move
    with the wand* carries them with the tip, *turn with the wand* turns them with it
    (about the tip, or about their centre when not moved); either or both.

  Each moved point gets a new capture (its confidence says it was moved by hand); Undo
  puts them back. Points not captured yet don't move, and the 3-point frame's own points
  can't be moved (that would move the frame).
- **Lines** are groups whose points are joined one by one, in the list's order: pick
  **line: direct** (straight from point to point) or **line: spline** (a smooth curve
  through every point) under the open group's row (**group** makes it a plain group again). The
  line is drawn on the views (orange, under the points) in Preview and Digitize, also
  while its points are grabbed with the wand; the group's row says its length (mm) and
  which points it leaves out (not captured yet). In a spline each point has a **tangent
  size** box beside its name: 1 the usual curve, 0 a sharp corner there, more is rounder
  and fuller (up to 5). Its points can be measured, typed or derived points (e.g. circle
  centres), mixed; reorder them (below) to change what joins what. Undoable.
- **The order of the list** (it is also the order a line joins its points):
  - **drag a point's row** (the selected rows, if it is one of them) onto another row: it
    goes before or after it (upper / lower half; a line shows where) and into that row's
    group, or out of its group if that row is in none. Onto a **group's row**: it joins
    that group, at its end; onto **"drop here: the end of the list"** (shown while
    dragging): last, in no group.
  - **drag a group's heading row**: the whole group goes before or after the row (a group
    is passed whole).
  - **▲ up / ▼ down** under the list (or **Alt+Up / Alt+Down**): the selected points one
    place, within their group (a point in no group passes a whole group). A group with
    all its points selected (click its row) moves as one row, like a point.
  - **Add to group…** under the list (or right-click a point: "add to" a group, "out of
    its group") puts the selected points in a group there is, at its end.
  All of these are undoable.
- **Undo / Redo** (Ctrl+Z, Ctrl+Y or Ctrl+Shift+Z; not while typing in a field): the open
  project's edits, newest first: points added, captured (also by Digitize), removed,
  renamed or typed, imports, groups made / renamed / moved, the list's order, the 3-point frame, joining or
  discarding waiting points,
  and the reference pieces (remove / add back, group / ungroup, make origin: undone by
  the opposite change, so an undone group or ungroup is formed again from where the
  pieces are now). The buttons' tooltips say what they would undo / redo. The history
  is a **tree**: an edit made after an undo starts a new branch and the old one stays;
  Redo follows the branch last on. **History** (next to Redo) shows the tree, oldest
  first (branches indented, ↳; undone or other-branch edits greyed; ● where the project
  is): click any edit to go there (the edits in between are undone, then redone down
  that branch). The history lasts while the program runs (the latest 200 edits per
  project; the oldest branch tips go first); showing or hiding a point and picking the next point are not
  steps.
- **Colours:** the wand's markers are green in every job (outlined, with their IDs),
  the reference board blue, other markers yellow.
- **Reference board per job:** Digitize, Calibrate camera and Measure take the board
  screen's board automatically when it is showing (its real square size), and the
  settings say which board and size will be used. Jobs that want a particular layout
  suggest it with a button to show it (Calibrate: calib, Measure: measure).
- **Jobs:** Preview runs whenever no other job does (at start, and again after another
  job stops). It draws the markers (the wand green, others yellow, with IDs) and board corners (reference
  blue, target orange, probe magenta) on each view, with the detection time and
  sharpness per camera. Pivot and Digitize outline the markers they use with their IDs
  too (wand green, reference board blue). **Pivot** uses every open calibrated camera (cameras without a
  calibration are left out): pick the probe file, tip type and goals, Start, and tilt
  the probe about its tip in a dent. Each view shows the probe points (green), the pivot
  (magenta cross), the estimated tip (red circle) and a border by state (green =
  sample taken, yellow = seen, orange = too fast, magenta = ball lifted). Save turns
  green when the goal is met; it writes the tip into the probe file and the raw
  samples, like the `pivot` command. If there are too few samples, Save says so and
  the pivot keeps going. The tip choice "as in the file" says what the chosen probe
  file has now (e.g. ball, radius 5 mm).
- **Map probe** (one camera: pick it, or the first calibrated one): turn the prism probe,
  holding still now and then; markers turn green once their face has enough views,
  and the numbers list the faces and neighbour pairs still short. Save (green when
  there are enough views) builds `output/probes/<design>.map.json` like `map-probe`;
  a tip already pivoted in that file is kept (pivot again to be sure).
- **Map reference** (one camera): film the printed pieces (reference board, target
  board, loose markers) holding still now and then, two or more in view; mapped pieces
  turn blue. Save builds `output/reference_maps/<name>.refmap.json`. See
  [REFERENCE_MAP.md](REFERENCE_MAP.md).
- **Digitize** (one camera): probe (the list says each probe's tip), the reference
  board, frames per point, measure from. **Reference board: automatic** (default) uses
  the board screen's board when the screen is showing (its real square size: the
  `measure` layout's are 24.48 mm at pitch 0.153, not the printed 30 mm), else the
  newest reference map if there is one ([REFERENCE_MAP.md](REFERENCE_MAP.md): measured
  from whichever mapped pieces are in view), else the printed board; or pick printed, a
  layout, or a map. The log says the square size (or the map's pieces) used. **New
  reference pieces: learn** (default; *Learn new pieces* button): a printed piece placed
  while digitizing joins the reference once seen with it, the camera still
  ([REFERENCE_MAP.md](REFERENCE_MAP.md#adding-a-piece-while-digitizing)). **The
  size must be right**: a wrong size makes every point move as the camera moves. Press
  **Add point here** (also the Project panel's **Add point**) to record a new point
  where the tip is now (the average of the frames since it last moved). Without the
  board in view (but the wand in view, a project open) the point is kept in camera
  coordinates, **waiting**: don't move the camera; when the board is back, Digitize shows
  a camera check (the board's pose then and now, and how far the whole picture shifted)
  and **Camera didn't move: join** brings the waiting points in, or **Discard** drops them.
  **Auto-capture**
  (off by default; a setting, and a button to switch it while running) also records a
  point whenever the tip is held still. Fit limits: the reference board 1.0 px, the wand
  2.0 px (its marker corners fit to ~0.8 px, more while moving). The overlay and the live
  tip numbers are steadied over the last 8 frames (*view smoothing*; started again when
  the camera or the wand really moves); captures average their own frames. **Flickers**: the
  board or the wand missed (or fitted worse than its limit) for up to 0.5 s stays on the
  view where it was last seen (Preview too), and the frames collected for the point are
  kept. When both are seen again, each frame in the gap where the wand was seen is filled
  in: the board's pose interpolated between before and after the gap (if it moved less
  than 5 mm / 2° across it), so that wand reading is used, not lost (the numbers show
  "frames kept across flickers"; the frames CSV marks them `board = interpolated`).
  Frames where the wand itself was missed add nothing (they would only repeat their
  neighbours). Add point during a flicker waits for it to end (up to 0.5 s); missed for
  longer, the point waits for the board as above. Each point is saved as it is
  captured (`output/measurements/points/points_<time>.csv` + `_frames.csv`, or the
  project's folder). **Undo last point** removes a bad touch. Finish or Stop ends it
  with the summary in the log.
- **Calibrate camera** (any open camera, with or without a calibration): the board
  shown with (the `calib` scene sets the square size; or a printed board), goals and
  lens model. Move the reference board around the view and hold still; views are
  captured by themselves (beep), red cells still need the board. A **phone lens**
  first focuses: hold the board at your working distance; once it has been steadily in
  view for 2 s the focus locks there (the file records it). Save (green when the goals
  are met) writes `output/calibrations/<camera>.calib.json`, moves the one it replaces
  to `old/`, saves the raw frames / detections under `captures/calib_live/`, and the
  open camera uses the new calibration at once. Stop on a phone lens puts its focus
  back where its old calibration holds.
- **Calibrate on screen** (a webcam on a stand, the board screen showing): put the
  screen down in the camera's view, tilted, and let go; the board steps across the
  screen (no shake, no blur), then the next placement where the red cells are. The
  board screen goes back to its layout at the end. Details: docs/CAMERAS.md. Not
  tested end to end yet.
- **Reference pieces** (Project panel, docs/REFERENCE_MAP.md): the pieces of the
  project's reference, laid out like the point list (centre x, y, z mm; a group of
  markers as a heading with its markers under it; removed and seen pieces last);
  ✕ / add back, Group selected, **make origin** (the points move into the new
  origin's frame). Digitize writes an **ERROR** when a reference piece has
  moved (off from the others, with how many mm).
- **Measure (test)** uses every open calibrated camera against the exact truth of the
  board screen's `measure` scene: one camera is `measure-live`, several are
  `measure-multi` (fused; a frame group is taken when every camera has a new frame, so
  the slowest sets the pace). Hold still to collect a capture (beep, errors in the
  log), then move or turn the screen. Save writes the per-frame CSV
  (`output/measurements/measure_live/` or `measure_multi/`) and the summary to the log.
- **Project panel:** pick or create a project, import a point list (CSV), and Digitize
  captures into it by name, point after point; click a point to capture it (again),
  set a 3-point frame from three captured points, export CSV. No names needed: Add point
  and captures with no point waiting make P1, P2, ... Each row: a tick box, the eye,
  the name (double-click to rename), x / y / z (double-click to type a value), the
  confidence (a dot and the tip's scatter; hover for details) and an ✕ to remove it.
  Tick several (or the header box for all) and **Delete selected**. **Reference pieces**
  lists the pieces the project measures from, with ✕ to remove one
  ([REFERENCE_MAP.md](REFERENCE_MAP.md#the-projects-reference-pieces)). Waiting points show
  their camera coordinates in italics. The panel says when Digitize isn't running. See [PROJECTS.md](PROJECTS.md).
- **Remembered between runs** (`output/ui/settings.json`, written by the program as
  commands succeed): the cameras open last (a **Reopen** button when none is open; the
  phone's camera never starts by itself), the board screen's monitor, layout and
  pitch, the last job and each job's options, the project open last.
- **Overlay:** Digitize shows the wand's tip (red crosshair, "tip") whenever the wand
  is seen, and every captured point of the project where it is in space (a cyan ball with
  its name; yellow for the point selected to capture again). Each ball is drawn 4 mm in
  radius at its real distance (true perspective: half as big at twice the distance), and
  farther ones are drawn first, so near and far points tell apart without moving the camera.
  The **View** menu (beside the eyes) sets how points are drawn: *perspective* (a ball of
  the given radius, default 4 mm, at its real distance) or *fixed* (the same radius at
  every distance); the smallest and largest radius (pixels of the camera picture: in
  perspective, far points never vanish and near ones never swamp the view); names on or
  off and their size; Reset to defaults. Remembered with the eyes
  (`output/ui/settings.json`). Preview shows the points
  too, in every calibrated camera. **The points need the reference board in view**:
  they are measured from it, and placed by it (with the square size they were measured
  with), so they stay in place as the camera or the object moves. Without the board,
  Digitize says so in the hint and shows the tip's x/y/z in the camera's frame ("not
  recorded"); its **measure from: the camera** setting records without a board (the
  camera must not move; see [PROJECTS.md](PROJECTS.md)). Eyes (as in Blender) switch them: one beside each point in the project list,
  one for all points (in the list's header, and "points" under the job) and one for
  the tip ("tip" under the job). A point's eye is kept in project.json; the other two in
  the settings.
- **Live views:** click one to make it full width. Views show what the camera sees
  (not mirrored); "mirror" flips one like a selfie (remembered per camera).

## Security

The server listens on 127.0.0.1 only. On top of that:

- every request needs the run's key (cookie: HttpOnly, SameSite=Strict), so another
  program or page on this PC can't watch the cameras or send commands;
- the Host header must be `127.0.0.1:<port>` or `localhost:<port>` (stops web pages
  that point their own domain name at 127.0.0.1);
- commands (POST) must come from the page itself (Origin) and be JSON;
- the page only loads its own scripts (Content-Security-Policy) and can't be framed;
- only the files in `spt/ui/static/` are served, by name.

## Code

| File | What |
|---|---|
| `spt/ui/server.py` | HTTP server, checks, `/events` (SSE), `/video/<camera>` (MJPEG), `/api/...` |
| `spt/ui/hub.py` | Camera hub: opens cameras, one reader thread each, live-view JPEGs, log |
| `spt/ui/jobs.py` | Job base class (option fields for the page's form, action buttons), Preview, Pivot, Map probe, Digitize |
| `spt/pivot_session.py` | The live pivot (sampling, lifted ball, solving, drawing, saving), shared with `pivot` |
| `spt/live_measure.py`, `spt/multi.py` | Live measuring and fusion, with the CSV and summaries shared by `measure-live` / `measure-multi` and the job |
| `spt/guided.py` | Guided calibration, with its drawing, report and saving shared by `calibrate-live` and the job |
| `spt/probemap.py`, `spt/digitize.py` | Map-probe and digitize sessions, with their drawing, hints and saving shared by the commands and the jobs |
| `tests/test_ui_jobs.py` | Map probe, Digitize, Calibrate and Measure jobs with synthetic frames (and a fake phone) |
| `spt/ui/screen.py` | Board screen: the persistent fullscreen window thread |
| `spt/ui/settings.py` | What the UI remembers between runs |
| `spt/ui/static/` | The page: `index.html`, `app.js`, `style.css` |
| `tests/test_ui.py` | Fake camera with synthetic boards; hub, Preview, server checks, MJPEG, SSE |

API (all JSON; POST needs the page's Origin):

| Request | Body / reply |
|---|---|
| `GET /api/options` | calibrations, webcams, phone lenses, monitors (with last pitch), layouts, jobs |
| `GET /api/state` | open cameras (fps, errors), phone status, job state, board screen |
| `GET /api/settings` | cameras open last, board screen, last job, each job's options |
| `POST /api/camera/open` | `{"calib": path}` or `{"camera": "nexigo" / "phone:main"}` |
| `POST /api/camera/close` | `{"key": "nexigo"}` |
| `POST /api/screen/show` | `{"monitor": 3, "layout": "touch", "pitch_mm": 0.153}` |
| `POST /api/screen/hide` | `{}` |
| `POST /api/job/start` | `{"name": "pivot", "options": {"probe": "...", "tip": "ball"}}` (fields in `/api/options`) |
| `POST /api/job/stop` | `{"save": true}` -> `{"lines": [...]}` |
| `POST /api/job/action` | `{"action": "undo"}` (the running job's `actions`) -> `{"lines": [...]}` |
| `POST /api/project/<what>` | `new` / `open` `{"name"}`, `close`, `import` `{"csv": text}`, `add` `{"name", "group"}`, `rename` `{"name", "new"}`, `remove` `{"name"}` or `{"names": [...]}`, `select` `{"name"}`, `set` `{"name", "axis", "value"}` (a typed coordinate, project frame), `frame` `{"origin", "x", "xy"}` (origin null = reference board), `export` -> `{"path"}` |
| `POST /api/shutdown` | `{}` |

# Design

Today every tool is its own command: it opens the cameras (and the phone link), runs
one OpenCV window, and closes everything when it ends. Moving from map-probe to pivot
to digitize means windows and cameras opening and closing, the phone restarting its
camera, and the board screen being re-shown.

The UI replaces that with **one long-running program** that keeps the cameras, the
phone link and the board screen open, and **a page in the browser** to watch and
drive it. The commands stay for scripting and tests.

## Curved monitors

On a curved monitor (an "1800R" screen bends left-right with a radius of 1800 mm) a
board drawn on the screen bends with it, by R (1 - cos(w / 2R)) for a board w mm wide:
on 1800R the measure layout's boards (200-350 mm) bend 3-8 mm. Set the monitor's
**curve radius** in the Boards window (kept per monitor; changing it shows the layout
again) and its boards are **measured bent, where they really are**:

- The scene saved for the layout keeps the radius (`curve_mm`). Each board's corners
  lie on the cylinder, keeping their length along the screen; a board's frame is the
  plane touching it at its centre column (so its middle is where a flat board's would
  be, its left and right edges come forward). Boards elsewhere on the screen are turned
  with the screen there, and Measure's truth, the touch targets and Digitize's
  automatic reference board all follow.
- A pose is solved as if the board were flat, then refined on its bent corners.
- Tested on synthetic photos of a 2560 x 1080, 1800R screen: the bend known, the
  target measures as well as on a flat screen; taken as flat, it is 25-37 mm off.
- **The radius must be right**: the bend scales with it (a radius 10 % off puts the
  bend 10 % off: 0.3-0.8 mm on the measure layout). A screen sold as 1800R may not be
  exactly that.
- **Camera calibration needs a flat board**: Calibrate camera with the board screen on a
  curved monitor, and Calibrate on screen there, are refused (use a flat screen or a
  printed board).
- Reference maps grown on a curved board screen keep the board's bend (`bend_mm` in the
  map's board), like a new board's marker dictionary.

The Boards window still says how far each board bends (green up to 0.05 mm: flat enough
even without the radius).

## What it looks like

```
+------------------------------------------------------------------------------+
| SPT  File  Undo Redo | Cameras  Boards  Calibrations | Preview* Digitize | Layout |
+----------------+-----------------------------------------+-------------------+
| Digitize:      |                                         | Project: Test 1   |
|  settings      |   live view, camera 1                   |  frame, reference |
|  [Start]       |   (detections, tip, points drawn)       |  pieces, points   |
|  tip x y z     |                                         |  P1 461.4 ...     |
|  On the view   |   live view, camera 2                   |  P2 481.8 ...     |
+----------------+-----------------------------------------+-------------------+
| > hold the tip still on the point                                            |
| log: 14:02 digitize: P3 captured ...                                         |
+------------------------------------------------------------------------------+
     Cameras, Boards and Calibrations open as floating windows over the page.
```

- **Menu bar:** File, Undo / Redo, the windows, the main jobs (Preview, Digitize) and
  Layout (which panes show).
- **Live views:** one per open camera, with the current job's drawings on top (what the
  OpenCV windows draw now); the caption says the camera's frame rate (and the phone's
  temperature). Click a view to make it large.
- **Settings pane:** the chosen job's options (the same ones the commands take), start,
  watch its numbers, save or cancel. The hint line says what to do next; beeps stay.
- **Project pane:** the project's points, frame and reference pieces.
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
2. **Jobs:** one class per tool with the same shape: `start(hub)`, `process(camera,
   number, data)` -> numbers, `draw(camera, view, scale)`, `state()`, `finish(save)` ->
   saved files. They wrap the existing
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

## Future uses this must not block

The rule: **all measuring logic stays in Python behind the HTTP + JSON interface**; the
page only shows and sends. Then:

- **Its own app window on the PC:** the same page installed as an app (Chrome / Edge)
  or wrapped in a small desktop shell (pywebview); the page doesn't change.
- **Phone or tablet as the screen:** the same page opened from the phone's browser,
  the PC still computing; needs listening on the local network instead of localhost
  only, with the session key.
- **Fusion 360 / Blender:** both embed Python, which can't easily take OpenCV or run
  cameras, so SPT stays a separate program. A small add-in talks to the same
  interface with the standard library (`urllib`): fetch named points, receive each
  captured point live, send a list of points to capture. File exports (CSV, OBJ, later
  STEP) stay alongside.
- **Phone without a PC:** needs the measuring maths on the phone (Kotlin / C++ port,
  or embedded Python); that cost is the same whatever the UI is.

## Decisions (agreed 2026-12-05)

- Standard library server (no new dependencies) rather than a web framework
  (FastAPI/Flask): simpler to install, enough for one user on this PC.
- Localhost only, with a session key in the link instead of a login.
- The commands stay; the UI is another way to run the same code.
