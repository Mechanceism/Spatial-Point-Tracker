# Probe

The probe carries a marker board and a tip. The first version is the **S23 showing a
ChArUco board on its screen**, with a pencil attached as a sharp tip. Later versions:
a 3D-printed triangular prism with markers on its faces and a wand through the
middle, with interchangeable sharp and ball tips.

## Probe frame

The probe board's frame, in mm: origin at the board's top-left outer corner, **x**
right, **y** down (towards the bottom of the phone), **z** into the board (behind
the screen). The tip is a point in this frame. For the S23 + pencil it is roughly
centred, about 50 mm above the top edge of the screen and 15 mm behind it:
`(29.9, -60.2, 15)` mm.

A probe file (`*.probe.json`) holds the board (with its true square size), where it
sits on the screen, and the tip: its type (`sharp` / `ball` + radius), the calibrated
offset, the hand-measured guess, and the pivot residual.

## 1. Board image for the phone

```
python -m spt probe-image                       # S23 defaults: 1080 x 2340, 425 ppi
```

This writes `output/probes/probe_s23.png` and `output/probes/probe_s23.probe.json`. The board is
4 x 8 squares of 250 px (about 15 mm), marker IDs 40-55, so it never clashes with
the reference (0-16) or target (20-29) boards.

Show the PNG **full screen** in the phone's gallery, in portrait with the controls
hidden. Turn brightness up, auto-rotate off, and use a long screen timeout.

## 2. Measure the displayed size

The gallery may scale the image slightly, and a scale error becomes a distance error
(2 % is about 7 mm at 35 cm). With calipers (plastic, or tape on the jaws), measure
between inner corners **6 squares down** (~90 mm), and 2 across (~30 mm) as a check:

```
python -m spt probe-scale --probe output/probes/probe_s23.probe.json --measured-mm 89.65 --squares 6
python -m spt probe-scale --probe output/probes/probe_s23.probe.json --ppi 425     # or from the spec sheet
```

Rescaling also rescales an already calibrated tip by the same factor (exact for a
pivot done with a fixed camera), so the order of the steps doesn't matter. The S23
uses the spec-sheet 425 ppi (14.941 mm squares); a caliper reading of "15 mm" was
rounded.

## 3. Pivot calibration

```
python -m spt pivot --probe output/probes/probe_s23.probe.json --calib output/calibrations/nexigo_n930e_fhd_webcam.calib.json --monitor 1
```

Put the tip in a small **dent** that won't move: a centre-punch mark, a small hole
in wood, the centre of a hex socket, or a dimple pressed into a pencil eraser. With
the screen facing the camera, **rotate the probe around the tip**, tilting left,
right, forward and back (up to about 30 degrees) without the tip moving.

Each pose satisfies `R_i @ tip + t_i = P` (P = the dent). Least squares over all poses
gives the tip and P, with poses that don't fit dropped (tip slipped, bad detection).
The view shows the **estimated tip as a red circle**, which should sit on the pencil
point and stay there while you rotate, and the pivot as a magenta cross.

Done (long beep) at 60 samples, 25 degrees of rotation spread, and a residual of 1 mm
or less. `q` saves the tip into the probe file, and every sampled pose goes to
`output/measurements/pivot/pivot_<probe>_<time>.csv`.

First result (S23 + pencil, NexiGo, 2026-11-27): 266 samples, 37 degrees spread, tip at
(28.4, -70.8, 16.2) mm after rescaling to the spec-sheet 425 ppi (the pencil point was
~61 mm above the screen edge, not the estimated 50), **residual 1.46 mm RMS**. The residual is mostly the geometry: the tip
is ~130 mm from the centre of a 60 x 120 mm board, so a 0.5 degree orientation error
alone moves it ~1.1 mm. Design rule for the printed probe: keep the tip close to the
markers, and make the marker area at least as large as the tip's distance from it.

## 4. Digitize (and the touch test)

```
python -m spt show --monitor 3 --pitch-mm 0.153 --layout touch
python -m spt digitize --probe output/probes/probe_s23.probe.json --calib output/calibrations/nexigo_n930e_fhd_webcam.calib.json --scene output/scenes/scene_touch.json --monitor 1
```

Every frame with both the reference board and the probe visible gives the tip in the
reference frame (`tip_ref = inverse(ref) * probe * tip`), shown live as a red circle.
When the tip has stayed within 1.5 mm RMS for 15 frames, those frames are averaged
into a point (beep). The tip must then move 10 mm away before the next one.

The `touch` layout shows a smaller reference board and 8 crosshair targets (T1-T8) at
exact positions, 20-260 mm from the reference. Points within 15 mm of a target are
matched to it and its error is reported. The error is split into in-plane (x, y) and
depth (z). Depth has a constant offset, because the tip touches the cover glass a
little in front of the pixels.

Output: `output/measurements/points/points_<time>.csv` (name, x, y, z, spread, frames, target, error) and
`..._frames.csv` with every frame's tip and both raw poses; its `board` column says `seen`, or
`interpolated` for a frame filled in across a flicker (the board missed for a moment: its
pose interpolated between the frames before and after; docs/UI.md).

### First touch test (S23 + pencil, NexiGo, Kamvas, 2026-11-27)

24 touches, 3 on each of T1-T8, 20-260 mm from the reference board:

- In-plane error **1.55 mm RMS** (worst 2.31). Almost all of it is a **constant
  +1.45 mm in x** at every target, near or far. y averages -0.25 mm.
- Depth: mean -1.57 mm with only 0.35 mm spread. That is the cover glass the tip
  rests on (above the pixels).
- With a constant offset removed, the in-plane error is **0.52 mm** (each target
  scored using an offset fitted to the other targets only). A corrected tip position
  fitted the same way gives 0.57 mm.

The two explanations for the constant offset fit equally well, because the phone's
orientation only varied by a median of 12 degrees:

1. **Tip calibration error** (the fit puts the tip ~1.1 mm further in x and ~1 mm
   in z than the pivot did). This rotates with the probe.
2. **Aiming parallax:** the crosshair is ~1.5 mm under the glass, so viewing it
   from an angle shifts where the tip gets placed. This stays fixed in the screen's
   frame.

To tell them apart: touch while looking straight down at each crosshair, and with the
phone turned well differently (sideways, tilted the other way).

## Printed prism probes

The printed probe is a **hexagonal prism** with markers glued on its six side faces
and the tip **on its axis** (a wand through the middle). Two designs were chosen with
`scripts/probe_size_sim.py`, a Monte Carlo comparison of marker layouts. Its numbers
compare designs; real errors run higher.

| Design | Faces | Across flats | Markers | IDs | Use |
|---|---|---|---|---|---|
| `hex30` | 6 x 30 mm wide, 60 mm long | 51.96 mm | 2 x 24 mm per face | 60-71 | small work, 0.4-0.8 m |
| `hex60` | 6 x 60 mm wide, 120 mm long | 103.92 mm | 2 x 48 mm per face | 72-83 | body lines, 1.5-2.5 m, 4K camera |

Why this shape (simulated tip error per frame, before averaging):

- **One small flat marker is unreliable** when it's the only face seen: its tilt is
  ambiguous (3-8 mm at 0.4-0.8 m for a 30 mm face). A triangle often shows only one
  face well.
- **A hexagon always shows 2-3 faces** at good angles: `hex30` gives 0.2-0.4 mm at
  0.4 m and ~1 mm at 0.8 m from any side, with tips 50-120 mm long.
- **With the tip on the axis**, twisting the probe doesn't move the tip, so length
  along the axis (two markers per face) matters more than face width.
- **Body lines need a 4K camera**: with the NexiGo even 80 mm faces drop out beyond
  ~1.5-2.5 m. With a 4K camera (UC40M zoomed out, estimated), `hex60` gives 0.6-0.9 mm
  at 1.5 m, 1.7-2.4 mm at 2.5 m, 3.4-4.6 mm at 3.5 m. 80 mm faces would reach 3.5 m at
  2.5-3.5 mm.

With the **S23 as the camera** (4K video, field of view from the phase 0
calibration), about 1.8x the NexiGo's pixels per degree:

| Probe, tip 80 / 150 mm | 0.4 m | 0.8 m | 1.2 m | 1.5 m | 2.5 m | 3.5 m |
|---|---|---|---|---|---|---|
| `hex30`, NexiGo | 0.2-0.3 | 1.0-1.1 | ~10 (unreliable) | not seen | | |
| `hex30`, S23 4K | 0.1-0.2 | 0.5-0.6 | 1.0-1.4 | 2.1-2.4 | not seen | |
| `hex60`, S23 4K | | | | 0.8-1.2 | 2.2-3.1 | 6-21 (side faces lost) |
| `hex60`, 4K camera (UC40M est.) | | | | 0.6-0.9 | 1.7-2.4 | 3.4-4.6 |

S23 **1080p** video is *worse* than the NexiGo (same pixels, wider view), so it only
helps at 4K. A 4K stream must reach the host and be detected at ~15 fps (~56 ms per
4K frame), with stabilisation off and focus locked.

```
python -m spt prism-template          # output/print/templates/<design>_template.pdf + <design>.prism.json
python scripts/probe_size_sim.py      # rerun the comparison (e.g. for a redesign)
python scripts/probe_size_sim.py --table small --cameras "S23 4K video"
```

The templates are letter-size wrap-around strips. Print at 100 %, check the 100 mm
bar, cut on the solid lines, crease the dashed folds, and wrap printed side out with
TOP away from the tip. `hex30` is one strip; `hex60` is two strips of three faces on
two pages. Faces are numbered counter-clockwise seen from the top. The `.prism.json`
holds the nominal 3D marker corners (origin at the prism centre, z up the axis away
from the tip, x through face 0); marker-map calibration measures the real layout
starting from it.

## Marker maps (measuring the glued probe)

Printing and gluing are never exact: a marker 0.5 mm / 1.5° off moves the computed
tip by ~2 mm on an 80 mm tip. A **marker map** measures the real layout from views
of the probe (`spt/markermap.py`):

- elements: each marker (its 4 corners as a square of known size; `m<id>`) or a
  ChArUco board (`b:<name>`), each with a pose in the map frame;
- `locate()`: the map's pose from every visible element at once (any faces);
- `refine()`: bundle adjustment of all frame poses and element poses, starting from
  the nominal design; the result is moved back onto the design frame by a best fit,
  so the nominal tip offset keeps its meaning. Scale comes from the printed marker
  size, so check the template's 100 mm bar.

Simulation (hex30, every marker glued up to 1.5-2° / 0.5-0.7 mm off, 40 views, 0.2 px
noise): layout error 0.61-0.83 mm -> **0.011 mm**, reprojection 4-5 px -> 0.25 px,
tip error per frame (80 mm tip) **2.0-2.2 mm -> 0.08-0.09 mm**, ~1 s to solve.

### Building a probe's map

```powershell
.venv\Scripts\python -m spt map-probe --design hex30 --calib output\calibrations\nexigo_n930e_fhd_webcam.calib.json
.venv\Scripts\python -m spt map-probe --design hex30 --calib output\calibrations\phone_5.calib.json --camera phone:main
```

Turn the probe slowly in front of the camera and hold it still now and then. A view
is kept when the probe is still, shows at least two faces, and is turned at least 8°
from every kept view. The panel lists faces still short of views (6 each) and pairs
of neighbouring faces never seen together; aim for ~40 views. `q` builds the map:
`output/probes/<design>.map.json` plus the raw views (`*_views.json`).

First map (printed hex30, NexiGo, 2026-12-05): 35 views, reprojection **1.08 px with
the design layout -> 0.44 px measured**; the markers sat 0.55-1.18 mm from the design.
Markers 60/61 (face 0) fit worst (0.62-0.64 px) with the fewest views (10-11).

### Pivot and digitize with a map probe

The map file *is* the probe file: `pivot` and `digitize` take a `*.map.json` wherever
they take a `*.probe.json`. The probe is located from every visible marker of the
map at once (`markermap.locate`); `--min-corners` then counts marker corners (4 per
marker, default 8 = two markers). The tip is stored in the map's `extras["tip"]`, in
the design frame (origin at the prism centre, z up the axis away from the tip), and
the design tip (0, 0, -80 for hex30) is the guess it is compared with.

```powershell
.venv\Scripts\python -m spt pivot --probe output\probes\hex30.map.json --calib output\calibrations\nexigo_n930e_fhd_webcam.calib.json --tip ball --ball-radius-mm 5
.venv\Scripts\python -m spt digitize --probe output\probes\hex30.map.json --calib output\calibrations\nexigo_n930e_fhd_webcam.calib.json --scene output\scenes\scene_touch.json
```

**Ball tips.** The pivot finds the **ball centre**; seat the ball in a hole or
countersink smaller than it (a 10 mm ball: a 5-8 mm hole) so it can't slide while
you rotate. `--tip ball --ball-radius-mm r` records the type (once; later runs keep
it). Digitized points are the ball centre. In a hole or countersink that is a point
on the hole's axis; on a flat surface it is one radius off the surface (surface-normal
compensation is not built yet). In the touch test the targets lie on the screen, so a
target's expected tip is one radius in front of it (towards the camera, -z) and the
errors are measured from there.

Besides the pose CSV, `pivot` now saves the raw detections of every sample
(`pivot_<probe>_<time>.json`), so the tip can be re-solved against a later map.
Rebuilding a map that already has a tip keeps the tip (both maps are fitted onto the
design frame, so it moves very little) and says to pivot again to be sure.

Simulation (hex30 glued ~1° / 0.5 mm off, 27 poses about the ball centre, 0.15 px
noise): with the measured map the tip is **0.03 mm** off (residual 0.13 mm); with the
design layout, 0.71 mm off (residual 0.89 mm).

**Tilt, not twist.** With the tip on the probe's axis, twisting the probe in the hole
pins the tip across the axis but not along it; only tilting does. The pivot's goal
(`--spread`, 25°) counts the **tilt** of the tip-to-probe line, twist excluded (it
used to count the whole rotation, twist included).

First ball-tip pivot (hex30, 10 mm ball, NexiGo, ~0.4 m, 2026-12-05): 660 of 674
samples, **residual 0.87 mm RMS** (worst 2.0), tip at (0.17, -0.43, **+81.57**) mm:
on the axis, at the TOP end of the prism (the template went on the other way round;
harmless, the map measured the real markers). The residual is mostly camera depth
(0.79 mm along the view, 0.35 / 0.14 across) and does not depend on 2 vs 3 faces
seen. The run was mostly twist (180°) with only **20° of tilt**; the first and second
halves give tip lengths 0.7 mm apart, so a re-run with 25-30° of tilt in every
direction should firm up the length.

Second run, same hole, leaning 25-30° each way: 505 of 513 samples, **28° of tilt**,
residual 0.97 mm RMS (worst 2.2), tip **(0.06, -0.59, 80.81) mm** (saved). This one
holds together: its halves give 80.62 / 80.65 mm, bootstrap sd 0.08 mm along the
axis. Run 1 was 0.76 mm longer, far more than its own scatter (0.14 mm), so with
little tilt the length picks up a bias (the depth error leaks into it); trust the
tilted run. The hole came out within 0.8 mm in both runs (ball seating). The
per-frame residual (~0.9 mm) is almost all camera depth and does not depend on the
probe's orientation.

Check by hand: the map frame's origin is the prism centre (30 mm from each end), so
the ball's far side should be about 80.8 - 30 + 5 = **55.8 mm** from the TOP end face.

**Does the ball climb out of the hole?** With a printed ball (layer lines) it feels
like it. In both runs the NexiGo saw the hole from the side (hole axis 78° from the
view), so "up out of the hole" is roughly the camera's vertical: the ball centre moved
only 0.14-0.24 mm (sd) along the hole axis, slow drifts ±0.2-0.4 mm. Most of the
residual is camera depth (0.9 mm), and it drifts slowly rather than jumping frame to
frame. It does not repeat at the same orientation between runs, so it is not a fixed
bias that could be calibrated out; part of it may be the ball shifting sideways, which
one camera cannot tell from depth error. Remedies: seat the ball on a smooth metal
edge (the inner edge of a flat washer, or a countersink in metal or hardwood), press
along the wand while tilting, and for digitizing, a steel bearing ball instead of a
printed one.

### Ball lifted, and several cameras

**Ball lifted:** once a camera has `--lift-after` samples (30), a pose that puts the tip
more than `--lift-mm` (2 mm) from that camera's pivot is not sampled: the border turns
magenta, a low beep sounds and the panel says to press the ball back in. The count of
skipped frames is printed at the end.

**Several cameras:** `--calib` takes one calibration per camera (webcams and phone
lenses; `--camera` overrides them in the same order). Each camera has its own pivot
point in its own frame and they share the tip, so no camera needs to know where the
others are (`solve_pivot(poses, groups)`). The views are shown side by side. The
summary gives each camera's samples and residual, and the tip each camera alone would
give.

```powershell
.venv\Scripts\python -m spt pivot --probe output\probes\hex30.map.json --calib output\calibrations\nexigo_n930e_fhd_webcam.calib.json output\calibrations\phone_5.calib.json
```

Simulation (vertical wand, two cameras looking horizontally, pose noise 0.9 mm in depth
and 0.2 mm across): tip error 0.29-0.31 mm for either camera alone, **0.19 mm** together
at 70° apart (0.24 mm at 40° or 90°). The tilt goal is checked per camera (tilt is
measured in each camera's frame).

First two-camera pivot (NexiGo + S23 main lens 4K, ~0.44 / 0.47 m, 2026-12-05): 975 of
1021 samples, 26° tilt, **residual 0.77 mm** (NexiGo 0.71, phone 0.84), 122 frames
skipped as "ball lifted". Joint tip **(-0.16, -0.63, 80.01) mm** (saved). Each camera
alone: NexiGo **80.81** (exactly its single-camera run 2 value; halves 80.65 / 80.95),
phone **79.21** (halves 78.44 / 79.62). The 1.6 mm disagreement is far above either
camera's scatter, so at least one has a bias along the axis. Letting each camera's
depth be scaled freely, the best fits are NexiGo × 0.985 and phone × 1.015, and the
tips then agree within 0.35 mm (80.16 / 79.81). That hints at a ~1.5 % depth-scale
bias of opposite sign per camera (calibration focal length / focus), but the residual
barely improves, so the pivot alone can't say which camera is right: it needs an
outside check (calipers: ball far side to the TOP end face, 55.0 mm for the joint tip,
55.8 for the NexiGo's, 54.2 for the phone's).

**Calipers (user, 2026-12-05):** TOP end face to the far side of the ball **55.0 mm**,
to the ball's side (its centre) **50.0 mm**, so the ball centre is 80.0 mm from the
prism centre. The prism and template are within 0.04 mm of the design (the map's
origin holds). The **joint pivot (80.01 mm) matches**; the NexiGo alone was 0.8 mm long
and the phone alone 0.8 mm short. The calibrations rule out a plain focal-length
error as the cause (fx known to 0.08 % / 0.15 %, a 1.5 % error would be 10-20 sigma), so
each camera's length bias is more likely orientation-dependent pose error from its
side of the probe, and two cameras on different sides cancel much of it. Lesson: pivot
with two cameras at different angles; one camera alone can be ~1 % off in length.

**Touch test with the hex30 + ball on the Kamvas (2026-12-05): not a valid test.**
17 points, in-plane 2.77 mm RMS (worst 5.0), depth error **+1.90 mm** (sd 0.60) where about
-1.5 was expected (the glass). The errors are not a fixed tip offset: an axial tip-length
term only halves them. Their common part, about (+0.4, -2, +2) mm, points roughly
*away from the camera* (camera at (212, 249, -295) mm in the reference frame, ~34° off
the screen normal): the probe comes out ~3 mm deeper than the screen board along the
camera's view. Candidates: the emissive board under the cover glass seen at an angle
(the same Kamvas bias as in the fusion runs), and the NexiGo's own ~1 % depth bias on
the probe. The main problem is the setup: **a ball slides on smooth glass**
(capture scatter up to the 1.5 mm limit), and aiming over a crosshair 1.5 mm under the
glass is uncertain. A ball tip needs **seats** (countersinks) at known positions on a
non-emissive surface: see GOALS.md.

The printed ball is **oval, 9.6-10.15 mm**: its contact radius varies by about ±0.28 mm
with direction, which limits both the seat in a hole and the radius compensation on a
surface. A steel bearing ball (round to microns) removes that.

## Loose markers (reference maps)

`python -m spt marker-sheets` writes `output/print/markers/loose_markers.pdf`: one size per
letter page, packed as tightly as the white border allows (one cell, marker / 7):

| size | per page | IDs |
|---|---|---|
| 165 mm (largest on letter) | 1 | 100 |
| 90 mm | 2 | 101-102 |
| 75 mm | 4 | 103-106 |
| 50 mm | 9 | 107-115 |
| 35 mm | 20 | 116-135 |
| 25 mm | 42 | 136-177 |

Loose markers use **DICT_5X5_250** (IDs 100-249). Its first 100 markers are exactly
DICT_5X5_100, so the boards (0-55) and prisms (60-83) are unchanged; the PC's marker
detector and the phone app (0.11) read DICT_5X5_250. Cut on the grey lines (they keep
the border), stick flat, each ID once per setup.
