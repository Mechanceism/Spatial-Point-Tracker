# Reference maps

One reference board only covers what the camera can see while that board is in view.
A **reference map** ties several printed pieces together: the reference board, the
target board and the loose markers (`output/print/print_all_letter.pdf`, one of each
ID). Mapping measures where each piece really is; Digitize then measures from
**whichever mapped pieces are in view**, so the camera (or the object) can move further
and the reference board doesn't need to be visible.

The map's origin is the **printed reference board** (its own frame: x right, y down,
z into the board) unless another board or group is **made the origin** (below). Points
measured from a map are in the origin's frame, the same as points measured from that
board alone, so a project can mix both, as long as the board hasn't moved.

## The pieces

| piece | size | IDs |
|---|---|---|
| reference board | 7 x 5 squares, 30 mm | 0-16 |
| target board | 5 x 4 squares, 25 mm | 20-29 |
| loose markers | 165, 90, 75, 50, 35, 25 mm | 100-177 (sizes from `output/print/markers/loose_markers.json`) |
| more loose markers (Boards window, *make loose markers*) | chosen | free IDs from 178 on, a **set** (below) |
| new boards (Boards window, *make a board: new board*) | chosen grid and size | free IDs from 178 on, a **set** (below) |

**Sets.** Each new board or marker sheet made in the Boards window is a set:
`output/print/custom/<name>.pdf` and `<name>.set.json` (its IDs and sizes, and how it was
made). Maps and Digitize know a set's pieces only while it is **included**, and none is
when SPT starts: include the ones in use (Boards window, or File, Include a set: the
recent ones). There are only 72 IDs for sets (178-249), so a new set takes IDs no
included set uses, and may reuse the IDs of one left out; two sets with the same IDs
are never included together (refused, naming the IDs), since a camera can't tell their
prints apart. **Renumber** makes a set again on IDs free now (a new PDF to print). A set's
JSON kept elsewhere comes back with File, Import board / marker set. Including a set
warns if the project's map has markers with its IDs at another size (learned from
another print). A job running when a set is included or left out keeps the sets it
started with: Stop and Start it to use the change.

**A project keeps its sets.** The sets included while a project is open are its sets
(`sets` in project.json); opening the project (or SPT starting with it) includes exactly
those and leaves the others out, so each project measures with its own prints even
when two projects' sets share IDs. A new project starts with the sets included at the
time. A project's set whose file is gone stays listed (the log says so) until it is
imported again.

The wand's markers (60-83) are never part of a map. The board screen's reference board
uses the **same IDs as the printed one**: hide the board screen while mapping or
measuring with printed pieces (Map reference and Digitize warn in the log).

## Placing them

- Stick every piece **flat** on something rigid, fixed to the object. **Nothing may
  move afterwards**, relative to the object or to the other pieces: a moved piece puts
  every point measured from it in the wrong place (map again).
- Put the reference board where it is often in view.
- Spread pieces so that, from every place the camera will be, **one board or two
  markers** are in view. Bigger markers far from the camera, small ones close.
- Accuracy is best with several pieces in view, close to the points measured. One small
  piece alone, far from the points, gives a few mm (mostly in depth).
- Measuring the printed scale with calipers is still the best check (docs/PHASE0.md:
  the reference board's 5 squares across = 150 mm).

## Mapping (browser UI: Map reference)

1. Open a calibrated camera. Hide the board screen.
2. Pick **Map reference**; give the map a name (default `reference`); start from a new
   map, or *add to* a saved one (new pieces join it; its pieces are measured again).
3. Start, then move the camera (or the object) around the pieces, **holding still a
   moment** for each view. A view is kept (beep) when the picture holds still, it shows
   two or more pieces, and it is new: a piece with fewer than 3 views, or turned 8° from
   the kept views.
4. Pieces are blue once mapped, orange until then. An orange piece joins the map when
   two kept views **agree** on where it is: show it **together with mapped pieces**, from
   two or more angles. Pieces link through each other: a marker next to the target
   board can be mapped from views that never show the reference board.
5. The numbers say what is mapped, what is seen but not mapped yet, and what needs more
   views. Save (green once there are enough views) builds the map:
   `output/reference_maps/<name>.refmap.json` (+ `_views.json`, the raw observations).

The build is a bundle adjustment over every kept view with the reference board held
still (`spt/markermap.py: refine`). The report lists each piece: its views, its centre
in the reference board's frame, how far the adjustment moved it from where it was
linked, and its fit. A fit above 1.5 px is flagged: that piece is probably not flat, or
moved while mapping.

## Adding a piece while digitizing

Realised mid-project that the camera won't see everything? Stick another printed piece
where the camera **and the current reference** both see it, and keep going: with
Digitize's **new reference pieces: learn** (default on; the *Learn new pieces* button
switches it while running), a printed piece seen together with the reference joins it.

1. Place the piece (flat, fixed to the object) so it is in view together with the
   reference (the board, or mapped pieces).
2. Keep the camera still for a moment (about half a second). The numbers list it under
   "new pieces seen" until it joins; then a beep and "learned ...", and it is listed in
   "reference pieces". A board joins from one camera position. A small marker seen
   head-on can have two tilts that fit; it waits for a view that tells them apart: move
   the camera a little and hold still again.
3. Now move the camera: the new piece carries the reference wherever the old one is out
   of view. Points already measured keep their coordinates (the origin is still the
   reference board).

The grown reference is saved as a reference map at once (the map you started from, or
a new one, `<project> <time>.refmap.json`), and the captures from then on name it. At
Finish it is measured properly (the bundle adjustment of the views kept) and the report
is in the summary; **Stop** leaves it as learned (not adjusted), e.g. to quit without
changing the map. A piece learned from a single camera position is less accurate than
one mapped from several angles, mostly in depth; for the best accuracy, map from a few
angles (Map reference, *add to* that map).

**With the board screen** as the reference, only loose markers are learned (the
screen's boards have the printed boards' IDs). The map is marked as rooted on the
screen's board for that layout, and Digitize uses it again whenever that layout is
showing; *automatic* never uses it for the printed board.

## The project's reference pieces

The Project panel lists the pieces of the project's reference (**Reference pieces**):
the map it measures from (remembered in project.json as `ref_map`; while Digitize runs,
the live one with pieces just learned) and new pieces seen but not joined yet. It is
laid out like the point list: each row is a piece (its size under its name) and its
centre, x, y, z mm in the origin's frame; the origin is first, marked *origin*. A group
of markers is a heading (its size, **make origin**, **ungroup**, ✕ for the whole group)
with its markers under it (its arrow folds them away), each with its own centre and ✕
to take it out of the group.
Then the markers in no group (tick them to **Group selected**), the **removed** pieces
(with **add back**) and the pieces **seen, not joined yet**.

- Each printed piece can be in the reference **once**: the list shows which are in
  use, so one isn't placed a second time somewhere else (a moved piece breaks every
  measurement made from it).
- **✕ removes a piece** from the map (saved at once, also while Digitize runs): no
  longer used, or to use it somewhere else. It stays in the list, struck through, with
  **add back** (puts it back where it was measured). Left where it was, a removed piece
  is ignored (not learned again); **placed somewhere else**, it is learned there. The map
  file keeps removed pieces under `extras.removed`, so this holds after a restart.
  Points already measured keep their coordinates.
- On the camera view, the pieces in view are outlined by status: **blue** in the
  reference, **orange** seen but not joined (yet), **grey** removed, **red** left out
  (off from the others, below).
- The origin can't be removed (nor ungrouped): make another piece the origin first.

## Changing the origin

**make origin** on a board or a group in Reference pieces makes that piece the origin:
the points' frame becomes its frame (x right, y down, z into it). Use it to measure
from a piece that stays (a printed sheet) instead of the board screen, or to keep the
frame on the part being measured.

- The whole map is re-expressed in the new piece's frame (removed pieces too), and the
  open project's **measured points move with it**: they stay where they are in space,
  only their coordinates change (the log says how many). Points in camera coordinates
  (waiting for the board) don't change.
- The old origin becomes an ordinary piece (it can be removed). **make origin** on it
  again undoes the change exactly.
- A single marker can't be the origin (seen alone it can flip): a board or a group.
- While Digitize runs, the frames being collected start again (they were in the old
  frame). The map file records the origin (`extras.root`).
- A board-screen map keeps working with the screen showing; with the screen hidden,
  pick the map by name in Digitize's reference setting (*automatic* takes a printed
  map then).

## Groups: a sheet kept whole as one piece

Markers held rigidly together (a printed sheet left uncut, markers stuck on one block)
are better used as **one piece**: tick them in Reference pieces, **Group selected**.
A group (`g:107-115`) is solved from all its corners at once, like a board: no flipped
tilt, and its depth is as good as the whole sheet's size allows (a single 50 mm marker
seen from one place can be several mm off in depth).

- Markers all from **one printed page** take the print's layout (exact, from
  `spt/markersheet.py`), so a member learned wrong is put right by the sheet (the log
  names it). If the print doesn't match where they were measured (cut apart?), they
  are grouped **as measured**.
- Grouped while Digitize runs, the group is then **measured from the camera's view**
  (one fit of all its corners; the members' places learned one by one are only a
  start). Grouped with no Digitize running, it is placed by those places.
- Each member has its own ✕ (under the group's row): **taken out**, the group carries
  on without it, and it is listed as removed (grey; add back puts it back in the
  group). **✕ on the group** removes the whole group: placed somewhere else, it is
  learned there again as one. **ungroup** splits it back into single markers where the
  group puts them.
- A sheet's paper isn't perfectly flat (~0.5 mm): a group fits to about 1 px at 0.6 m,
  so Digitize allows a reference map 2 px ("reference fit"), a single board 1 px.

## Measuring with it

Digitize's **reference board** setting lists the saved maps ("reference map: <name>").
*Automatic* uses the board screen's board when the screen is showing, else **the newest
reference map**, else the printed board alone. A pose needs one board (6+ corners) or
two or more markers (8+ corners): one small marker alone can flip, so it is not used.
The pieces in view are outlined in blue. Each capture records the map it was measured
with (`ref_map` in project.json), and Preview places a project's points with that map.

**Pieces that disagree.** The camera is placed from every mapped piece in view at
once, so a piece whose place in the map is off (learned with its tilt flipped, or
moved since) pulls the result, and by how much depends on which other pieces are in
view: covering one piece would then move every point. So each frame, a piece that
doesn't fit where the others put the camera (worse than 3 px, and 3x their own fit) is
**left out**: outlined **red**, listed under "left out (off from the others)", with a
hint. If it stays red, remove it (✕); placed somewhere new, it is learned again.
"reference fit" shows how well the pieces used agree (px).

Which piece is left out: the one whose removal leaves the others agreeing best (not
simply the worst-fitting one: a big board that moved drags the joint fit onto itself,
and the small pieces would look wrong).

**A piece that moved: an error.** Left out for 8 frames in a row (about 1/3 s), the
piece counts as **moved**: an **ERROR** in the log and the hint (low beep) saying how
far it is from where the reference has it (mm, measured with the camera placed by the
other pieces), and "MOVED" in the numbers until it fits again. Points measured from it
alone since it moved are off. If the **origin** moved, the other pieces keep the frame
(points stay right while they are in view): put it back, or make another piece the
origin. With **only two pieces** in view that disagree, there is no majority: the error
says they disagree by so many mm and asks for a third piece to tell which one moved
(meanwhile the origin, else the bigger piece, is trusted).

A piece learned from one camera position can be several mm off **along the line of
sight** and still fit perfectly from that position (it shows only once the camera
moves). A printed sheet kept whole is better used as one piece (a group), and
Map reference from a few angles measures single pieces properly.

## Code

`spt/refmap.py`: the printed catalogue, `RefObserver` (boards + loose markers in a
frame, grouped markers as their group), `RefMapSession` (keeping views, linking pieces
by agreeing views), `build_map`, `locate_map` (leaving out a piece that disagrees),
groups (`make_group`, `printed_layout`, `group_obs`), the origin (`origin`, `set_origin`),
`edit_reference` (remove, add back, group, ungroup, origin: a running session or a map
file). A project's points follow an origin change with `Project.reframe`. The job:
`MapReferenceJob` in `spt/ui/jobs.py`. Tests: `tests/test_refmap.py` (a synthetic layout whose far pieces link only through others; the built map within
0.5 mm of the truth).

## Later

Re-solving a map without losing points already measured from it; a map from two
cameras at once; mapping with the phone.
