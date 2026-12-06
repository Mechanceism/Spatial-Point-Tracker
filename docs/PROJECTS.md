# Projects

A project is the list of points to capture on one object, their captures, and the
coordinate frame the results are given in. It lives in
`output/projects/<name>/`:

```
output/projects/<name>/
  project.json                   point list, captures, 3-point frame, next point
  digitize_<time>.csv            each Digitize session's points (+ _frames.csv: every frame)
  <name>_points_<time>.csv       exports
```

## Point lists (CSV)

The format other programs use to hand SPT a list of points (Suspension-Calculator
included). A header row, then one point per row:

```
name,group,x,y,z
fl_upper_ball_joint,front left,1520.0,640.0,410.0
fl_lower_ball_joint,front left,,,
```

- `name` (required, unique): the point's name in exports.
- `group` (optional): shown as a heading in the list (left side, top face, ...). Groups can
  also be made, renamed, moved and turned in the page (see UI.md, Groups of points).
- `x`, `y`, `z` (optional, mm, in the project's frame): a nominal position; exports then
  give each capture's deviation from it.

Importing skips names that are already in the project.

## Capturing (browser UI)

1. **File**: New project (or Open project; the Project pane's list too). Optionally
   **Import points (CSV)**, a point list. Boards or markers made in the Boards window
   (sets) are used only once included: **File, Include a set** (REFERENCE_MAP.md, Sets);
   the project keeps them and includes them whenever it is opened.
2. Run **Digitize** (one calibrated camera, the reference board fixed to the object;
   with the board screen, leave *reference board* on automatic so its real size is
   used). **Add point** records a new point (P1, P2, ...) where the wand's tip is now.
   With auto-capture on, holding still also captures: the point the hint names (from an
   imported list), or with none waiting a new P1, P2, ...
3. The view shows the tip and the captured points where they are in space (the points
   need the reference board in view; Preview shows them too); the eye
   beside a point hides it from the view (kept in project.json), the one in the list's
   header hides all of them.
4. Click any point in the list to capture it next. Capturing a point again replaces the
   position used (earlier captures stay in the file); **Undo last point** takes the
   last capture back.
5. Editing the list: double-click a name to rename it, or x / y / z to type a value (in
   the project's frame; saved as a *typed* capture, the other two kept). The ✕ removes a
   point; tick several and **Delete selected** removes them together (a point of the
   3-point frame can't be removed: change the frame first).

### Confidence

Coordinates are in millimetres (the list's headers say so). Each point shows how far
to trust it: a dot and ±the tip's RMS scatter in mm (e.g. "±0.32 mm") over the frames
averaged (repeatability, not the whole error; hover for frames and notes).

| level | when |
|---|---|
| high (green) | scatter ≤ 0.5 mm, 3 frames or more |
| medium (amber) | scatter ≤ 1.5 mm; or a joined point (see below) that would be high |
| low (red) | more scatter, or fewer than 3 frames |
| typed (blue) | typed in by hand |

### The board out of view: waiting points

Measuring from the board, **Add point** with the board out of view (the wand in view)
keeps the point in the camera's coordinates, *waiting*, and warns: **don't move the
camera**. The list shows it in italics with its camera coordinates; the view draws it as
"(waiting)". When the board is back in view, Digitize shows a **camera check**: how far
the board's pose moved from just before the first waiting point (still: ≤ 3 mm and
≤ 0.5°) and how far the whole picture shifted (≤ 4 px). Then:

- **Camera didn't move: join** brings every waiting point into the board's frame using
  the board's pose now. A joined point is marked so (its confidence is at most medium).
- **Discard** drops the waiting captures (the points stay, uncaptured).

Joining is only right if neither the camera nor the board moved while the points
waited: the check helps, but it can't see a camera that moved and came back.

### Measured from the board, or from the camera

Digitize's **measure from** setting:

- **the reference board** (default, recommended): points are measured relative to the
  board fixed to the object, so they stay valid when the camera or the object moves.
  Without the board in view nothing is recorded (the hint says so; the numbers still
  show the tip's x/y/z in the camera's frame, marked "not recorded").
- **the camera**: no board; points are in the camera's own frame (mm, x right, y down,
  z away from the camera). **The camera must not move during the project**: a bumped
  camera puts every later point in a different frame. Depth (z) is a single camera's
  weakest direction.

A project keeps one: its first capture sets it (the reference board, or one named
camera), and captures from anything else are refused (use another project). The
Project panel shows it ("frame: ...").

Measured with a reference map ([REFERENCE_MAP.md](REFERENCE_MAP.md)), a capture is in the
printed reference board's frame and records the map (`ref_map`); Preview places the
points with it.

Captures are stored as measured (in the board's or the camera's frame), with their spread,
time, camera, probe and tip (`ball r5`: the position is the ball's centre). **The
reference board must not move relative to the object while a project is captured**: a
moved board is a different frame, and the points no longer fit together.

## Coordinate frame

By default the results are in the reference board's frame. A **3-point frame** is set
from three captured points (3-2-1), in the Project panel's *Frame from 3 points*:

- **origin**: the frame's origin;
- **+x point**: a point along +x from the origin;
- **x-y plane point**: any point in the x-y plane on the +y side.

z = x cross (plane point - origin): right-handed, mm. The table and the exports switch
to it once those three points have captures (until then the table shows reference
board coordinates, and says so); changing the frame never changes the captures
themselves.

## Export

**File, Export points (CSV)** writes `<name>_points_<time>.csv` in the project folder:

`name, group, x, y, z, spread_mm, captures, frame, nominal_x, nominal_y, nominal_z,
dev_x, dev_y, dev_z`

in the project's frame (`frame` says which), mm. Uncaptured points have empty
positions.

## Derived points

A derived point is kept in `project.json` with `"derived": {"kind": ..., "from": [names]}`
(kinds in spt/fits.py: midpoint, circle, sphere, plane, circle axis (`length_mm`), axis end
(`end` 0 / 1, `extend_mm`), intersection, projection (from a point and a plane point)) and
no captures; its xyz is worked out from its points whenever the project is loaded or
changed, and the CSV export writes it like any point. Made without keeping the points used,
it also has `"at"` (where it is, in the measured frame), `"info"` (the fit) and `"used"`
(where those points were) and stays at `"at"`; moving it changes `"at"`.

A plane can have a box: `"bounds": [names]`, the points whose smallest rectangle on the
plane (projected onto it) bounds it; projections onto the plane are held inside it. It is
worked out from those points like the plane; a plane made without its points keeps the box
it got in `"info"`: `"corners"` (4 corners, mm, the measured frame) and `"box_mm"` (its
size).

## Line groups

A group can be a line: `"groups": {"rim": {"line": "spline", "tangents": {"p4": 0.0}}}` in
`project.json` (a group not listed is a plain group). Its points, in the list's order,
are joined one by one: **direct** (straight) or **spline** (a cubic Hermite curve through
every point; each point's tangent is half the chord from the point before it to the one
after it, times its tangent size: 1 by default, 0 a corner, up to 5; spt/lines.py).
Points not captured yet are left out of the line. Not in the CSV export yet.

## Later

OBJ / Fusion 360 exports, moving the reference board during a project (re-registration).
Re-referencing (user idea, 2026-12-05): move the selected points, or all of them, by
touching a chosen point's new location with the wand (a translation; with three points,
a full move).
