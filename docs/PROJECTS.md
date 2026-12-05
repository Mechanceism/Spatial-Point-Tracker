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
- `group` (optional): shown as a heading in the list (front left, rear right, ...).
- `x`, `y`, `z` (optional, mm, in the project's frame): a nominal position; exports then
  give each capture's deviation from it.

Importing skips names that are already in the project.

## Capturing (browser UI)

1. Project panel: pick a project or **New**. Optionally **Import CSV** a point list,
   or **Add point** (named P1, P2, ...; double-click a name to rename it).
2. Run **Digitize** (one calibrated camera, the reference board fixed to the object).
   The hint says which point to touch; each capture is recorded under that name and
   the next point without a capture comes up. With no point waiting, a capture becomes
   a new point P1, P2, ... by itself: you can just touch points one after another.
3. The view shows the tip and the captured points where they are in space (the points
   need the reference board in view; Preview shows them too); the eye
   beside a point hides it from the view (kept in project.json), the one in the list's
   header hides all of them.
4. Click any point in the list to capture it next. Capturing a point again replaces the
   position used (earlier captures stay in the file); **Undo last point** takes the
   last capture back.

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

**Export CSV** writes `<name>_points_<time>.csv` in the project folder:

`name, group, x, y, z, spread_mm, captures, frame, nominal_x, nominal_y, nominal_z,
dev_x, dev_y, dev_z`

in the project's frame (`frame` says which), mm. Uncaptured points have empty
positions.

## Later

Derived points (midpoints, hole-rim circle fits, ball-joint sphere fits), OBJ / Fusion
360 exports, moving the reference board during a project (re-registration).
