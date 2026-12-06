"""Reference maps: the printed boards and loose markers measured into one frame.

The printed pieces (the reference board, the target board, the loose markers of
``output/print/markers/loose_markers.json``) are stuck around the object, flat and
still. A reference map says where each one really is, in the **reference board's own
frame** (the map's origin), so points measured from the map are in the same frame as
points measured from the reference board alone. With a map, Digitize measures from
whichever mapped pieces are in view: one board, or two markers, are enough.

Mapping (``RefMapSession``) films the pieces with one calibrated camera. A view is
kept when the picture holds still and shows two or more pieces. Each kept view where
mapped pieces are seen places the camera; an unmapped piece seen in it gets a
candidate position. A piece joins the map once two views agree on where it is (a
single small marker's pose can flip, so both of its solutions are candidates and the
views decide). The build is a bundle adjustment (``spt.markermap.refine``) of every
kept view, with the reference board held still.

Markers held rigidly together (a printed sheet kept whole, markers on one block) can be
**grouped** (``make_group``): one piece, ``g:<ids>``, whose members' corners are solved
together. A printed sheet's layout is known from the print (``printed_layout``), so a
grouped sheet is placed as precisely as a board, with no flip.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from . import paths
from .boards import REFERENCE, TARGET, BoardSpec
from .detect import BoardDetector
from .markermap import (FIRST_LOOSE_ID, Element, MarkerDetector, MarkerMap, Observation, locate, observe_markers,
                        refine, rigid_fit, square_corners)
from .pose import Pose, mean_pose, relative_pose
from .probemap import angle_deg

ROOT = "b:reference"  # the map's origin: the printed reference board
SUFFIX = ".refmap.json"
PRINTED_BOARDS = (REFERENCE, TARGET)
MIN_POINTS = 8  # corners for a pose from a map: two markers, or a board's 6+ corners (below)
MIN_BOARD_CORNERS = 6
REFERENCE_MAP_COLOR = (255, 120, 0)  # BGR blue: mapped pieces (the reference board's colour)
UNMAPPED_COLOR = (0, 160, 255)  # BGR orange: seen, not in the map yet


def root_map(square_mm: float, name: str = "reference", spec=None) -> MarkerMap:
    """A map of just the reference board (its square size as measured / shown; ``spec``:
    the board itself, e.g. bent on a curved board screen)."""
    m = MarkerMap(name, extras={"kind": "reference", "root": ROOT})
    m.add_board(spec if spec is not None else REFERENCE.scaled(square_mm))
    return m


def pieces_info(mmap: MarkerMap) -> list[dict]:
    """The pieces of a map for the page: key, name, kind, size, centre (mm, the
    reference board's frame); the origin first."""
    out = []
    org = origin(mmap)
    for k in sorted(mmap.elements, key=lambda k: (k != org, piece_order(k))):
        e = mmap.elements[k]
        row = {"key": k, "name": piece_name(k), "kind": e.kind, "origin": k == org, "size": _size_text(e),
               "xyz": [round(float(v), 1) for v in _centre(e)]}
        if e.kind == "group":
            centres = e.points().reshape(-1, 4, 3).mean(axis=1)
            row["members"] = [{"key": f"m{i}", "name": str(i), "out": i in e.group.get("out", []),
                               "xyz": [round(float(v), 1) for v in c]} for i, c in zip(e.group["ids"], centres)]
            row["layout"] = e.group.get("layout", "measured")
        out.append(row)
    removed = removed_pieces(mmap)
    for k in sorted(removed, key=piece_order):
        e = MarkerMap().add_element_json(k, mmap.extras["removed"][k])
        out.append({"key": k, "name": piece_name(k), "kind": e.kind, "origin": False, "removed": True,
                    "size": _size_text(e), "xyz": [round(float(v), 1) for v in _centre(e, removed[k])]})
    return out


def piece_order(k: str):
    """Sort key: the reference board, then boards, groups, markers (by ID)."""
    rank = 0 if k == ROOT else 1 if k.startswith("b:") else 2 if k.startswith("g:") else 3
    return (rank, f"{int(k[1:]):06d}" if rank == 3 else k[2:])


def _size_text(e: Element) -> str:
    if e.kind == "board":
        return f"{e.board['square_mm']:g} mm squares"
    if e.kind == "group":
        n = len(e.group["ids"])
        return f"{n} x {e.size:g} mm markers" + (", as printed" if e.group.get("layout") == "printed" else "")
    return f"{e.size:g} mm"


def _centre(e: Element, corners: np.ndarray | None = None) -> np.ndarray:
    """A piece's centre (map frame); a group's from the members in use."""
    pts = e.points() if corners is None else np.asarray(corners)
    if e.kind == "group":
        out = set(e.group.get("out", []))
        keep = [j for j, i in enumerate(e.group["ids"]) if i not in out] or list(range(len(e.group["ids"])))
        pts = pts.reshape(-1, 4, 3)[keep].reshape(-1, 3)
    return pts.mean(0)


def take_out(m: MarkerMap, key: str) -> None:
    """Take a piece out of a map, keeping where it was (extras "removed": it can be put
    back, and it is ignored while it stays there). Not the reference board: the origin."""
    if key == origin(m):
        raise ValueError(f"{piece_name(key)} is the origin: it can't be removed (make another piece the origin first)")
    g = group_of(m, key)
    if key not in m.elements and g is not None:  # one marker of a group: the group carries on without it
        e = m.elements[g]
        j = e.group["ids"].index(int(key[1:]))
        single = MarkerMap()
        single.add_marker(int(key[1:]), e.size, e.points(np.arange(4 * j, 4 * j + 4)))
        m.extras.setdefault("removed", {})[key] = {**single.element_json(key), "group": g}
        e.group["out"] = sorted(set(e.group.get("out", [])) | {int(key[1:])})
        return
    if key not in m.elements:
        raise ValueError(f"{piece_name(key)} is not in the reference")
    m.extras.setdefault("removed", {})[key] = m.element_json(key)
    del m.elements[key]


def put_back(m: MarkerMap, key: str) -> None:
    """A removed piece back where it was measured (a group's marker: back in its group)."""
    removed = m.extras.get("removed", {})
    if key not in removed:
        raise ValueError(f"{piece_name(key)} was not removed from this reference")
    g = m.elements.get(removed[key].get("group", ""))
    if g is not None and int(key[1:]) in g.group.get("out", []):  # taken out of a group: back into it
        g.group["out"].remove(int(key[1:]))
        removed.pop(key)
        return
    m.add_element_json(key, removed.pop(key))


def origin(m: MarkerMap) -> str:
    """The piece the map's frame is (its origin): the reference board unless changed."""
    k = m.extras.get("root", ROOT)
    return k if k in m.elements else ROOT


def origin_transform(m: MarkerMap, key: str) -> tuple[np.ndarray, np.ndarray]:
    """R, t taking the map's frame to ``key``'s own frame: X_new = R X_old + t."""
    e = m.elements.get(key)
    if e is None:
        raise ValueError(f"{piece_name(key)} is not in the reference")
    if e.kind not in ("board", "group"):
        raise ValueError(f"{piece_name(key)}: the origin must be a board or a group (a single marker can flip)")
    return e.R.T, -e.R.T @ e.t


def set_origin(m: MarkerMap, key: str) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Make ``key`` the map's origin: every piece (and every removed one) re-expressed in
    its frame, in place. Returns the transform (X_new = R X_old + t) and a report."""
    old = origin(m)
    if key == old:
        raise ValueError(f"{piece_name(key)} is the origin already")
    R, t = origin_transform(m, key)
    for e in m.elements.values():
        e.R, e.t = R @ e.R, R @ e.t + t
    removed = m.extras.get("removed", {})
    for k, js in list(removed.items()):
        e = MarkerMap().add_element_json(k, js)
        e.R, e.t = R @ e.R, R @ e.t + t
        removed[k] = {**js, **MarkerMap(elements={k: e}).element_json(k)}
    m.extras["root"] = key
    return R, t, [f"{piece_name(key)} is the origin now (was {piece_name(old)}): coordinates are in its frame; "
                  f"making {piece_name(old)} the origin again undoes it"]


def group_of(m: MarkerMap, key: str) -> str | None:
    """The group (in use) a marker belongs to, if any."""
    if not key.startswith("m"):
        return None
    mid = int(key[1:])
    for k, e in m.elements.items():
        if e.kind == "group" and mid in e.group["ids"] and mid not in e.group.get("out", []):
            return k
    return None


def groups_of(*maps: MarkerMap) -> dict[str, Element]:
    """The groups of maps, in use or removed (a removed group is still looked for as one
    piece: it joins again as one if moved)."""
    out: dict[str, Element] = {}
    for m in maps:
        for k, e in m.extras.get("removed", {}).items():
            if e.get("kind") == "group":
                out[k] = MarkerMap().add_element_json(k, e)
        out.update({k: e for k, e in m.elements.items() if e.kind == "group"})
    return out


def printed_layout(ids: list[int], sizes: dict[int, float] | None = None) -> np.ndarray | None:
    """The markers' corners as printed on one sheet (frame: x right, y up, z out of the
    paper; mm), 4 per marker in the order of ``ids``; None if they aren't all on one
    printed page (spt/markersheet.py lays the pages out)."""
    from .markersheet import layout, page_boxes, quiet

    sizes = loose_sizes() if sizes is None else sizes
    if any(i not in sizes for i in ids) or len({sizes[i] for i in ids}) != 1:
        return None
    size = sizes[ids[0]]
    first = min(i for i, v in sizes.items() if v == size)
    cols, rows = layout(size)
    per_page = cols * rows
    if per_page == 0 or len({(i - first) // per_page for i in ids}) != 1:
        return None
    boxes, q = page_boxes(size), quiet(size)
    out = []
    for i in ids:
        bx, by = boxes[(i - first) % per_page]
        x, y = bx + q, -(by + q)  # the page's y runs down
        out.append([[x, y, 0.0], [x + size, y, 0.0], [x + size, y - size, 0.0], [x, y - size, 0.0]])
    return np.array(out, float).reshape(-1, 3)


def group_key(ids: list[int]) -> str:
    ids = sorted(ids)
    run = ids == list(range(ids[0], ids[-1] + 1)) and len(ids) > 2
    return "g:" + (f"{ids[0]}-{ids[-1]}" if run else "+".join(str(i) for i in ids))


def make_group(m: MarkerMap, keys: list[str], sizes: dict[int, float] | None = None,
               max_print_mm: float = 6.0) -> tuple[str, list[str]]:
    """Group markers of a map into one rigid piece, where they are now. Markers all
    from one printed sheet take the print's layout (exact), placed by the best fit to
    where they were measured; a member off from that fit by more than a few mm was
    measured wrong, and the sheet now places it. Returns the group's key and a report."""
    keys = sorted(set(keys), key=piece_order)
    if len(keys) < 2:
        raise ValueError("pick two or more markers to group")
    for k in keys:
        if k not in m.elements or m.elements[k].kind != "marker":
            raise ValueError(f"{piece_name(k)}: only markers in the reference can be grouped")
        if k == origin(m):
            raise ValueError(f"{piece_name(k)} is the origin: it can't be grouped")
    ids = [int(k[1:]) for k in keys]
    measured = np.vstack([m.elements[k].points() for k in keys])
    size = min(m.elements[k].size for k in keys)
    key = group_key(ids)
    lines = []
    printed = printed_layout(ids, sizes)
    if printed is not None:
        use = list(range(len(ids)))
        for _ in range(2):  # fit, then again without members clearly off
            idx = np.concatenate([np.arange(4 * j, 4 * j + 4) for j in use])
            R, t = rigid_fit(printed[idx], measured[idx])
            off = np.linalg.norm(printed @ R.T + t - measured, axis=1).reshape(-1, 4).mean(1)
            ok = [j for j in range(len(ids)) if off[j] <= max(3.0, 2.5 * float(np.median(off)))]
            if ok == use or len(ok) < 2:
                break
            use = ok
        rms = float(np.sqrt(np.mean(off[use] ** 2)))
        if rms <= max_print_mm:
            c = printed.mean(0)
            g = {"ids": ids, "out": [], "layout": "printed"}
            e = m.add_group(key, printed - c, g, size, R=R, t=R @ c + t)
            lines.append(f"grouped {', '.join(map(str, ids))} as printed on their sheet "
                         f"(the print matches where they were measured within {rms:.1f} mm)")
            moved = [f"{i} ({off[j]:.0f} mm)" for j, i in enumerate(ids) if off[j] > 3.0]
            if moved:
                lines.append("  measured off, now placed by the sheet: " + ", ".join(moved))
        else:
            printed = None
            lines.append(f"the print doesn't match where they are ({rms:.0f} mm: cut apart?): grouped as measured")
    if printed is None:
        c = measured.mean(0)
        e = m.add_group(key, measured - c, {"ids": ids, "out": [], "layout": "measured"}, size, t=c)
        if not lines:
            lines.append(f"grouped {', '.join(map(str, ids))} where they were measured")
    for k in keys:
        del m.elements[k]
    del e
    return key, lines


def ungroup(m: MarkerMap, key: str) -> list[str]:
    """A group back into single markers, each where the group puts it (markers left
    out of it stay removed)."""
    e = m.elements.get(key)
    if e is None or e.kind != "group":
        raise ValueError(f"{piece_name(key)} is not a group in the reference")
    if key == origin(m):
        raise ValueError(f"{piece_name(key)} is the origin: make another piece the origin before ungrouping it")
    for j, i in enumerate(e.group["ids"]):
        if i not in e.group.get("out", []):
            m.add_marker(i, e.size, e.points(np.arange(4 * j, 4 * j + 4)))
    del m.elements[key]
    return [f"{piece_name(key)}: back to single markers"]


def group_obs(obs: Observation, groups: dict[str, Element]) -> Observation:
    """Markers of a group (its members in use) as one observation of the group."""
    if not groups:
        return obs
    obs = dict(obs)
    for gk, e in groups.items():
        out = set(e.group.get("out", []))
        idx, px = [], []
        for j, i in enumerate(e.group["ids"]):
            mo = obs.get(f"m{i}")
            if mo is None or i in out:
                continue
            del obs[f"m{i}"]
            idx.append(4 * j + np.asarray(mo[0], int))
            px.append(np.asarray(mo[1], float).reshape(-1, 2))
        if idx:
            obs[gk] = (np.concatenate(idx), np.vstack(px))
    return obs


def split_obs(obs: Observation, groups: dict[str, Element]) -> Observation:
    """Group observations back into their markers' (the inverse of group_obs)."""
    out = {}
    for k, (idx, px) in obs.items():
        e = groups.get(k)
        if e is None:
            out[k] = (idx, px)
            continue
        idx = np.asarray(idx, int)
        for j in sorted(set(idx // 4)):
            sel = idx // 4 == j
            out[f"m{e.group['ids'][j]}"] = (idx[sel] % 4, np.asarray(px)[sel])
    return out


def removed_pieces(m: MarkerMap) -> dict[str, np.ndarray]:
    """Removed pieces: key -> corners (map frame) where they were."""
    out = {}
    for k, e in m.extras.get("removed", {}).items():
        out[k] = MarkerMap().add_element_json(k, e).points()
    return out


def remove_piece(path: Path, key: str) -> None:
    """Take a piece out of a saved map (kept as removed: it can be put back)."""
    edit_map_file(path, "remove", key)


def restore_piece(path: Path, key: str) -> None:
    edit_map_file(path, "restore", key)


EDITS = ("remove", "restore", "group", "ungroup", "origin")


def edit_reference(target, op: str, arg, current: Observation | None = None) -> list[str]:
    """Change a reference's pieces: ``op`` remove / restore (a key), group (keys), ungroup
    (a key), origin (a key: the frame becomes that piece's). ``target``: a running RefMapSession (its views follow; ``current``, the
    frame now, helps place a new group) or a MarkerMap."""
    live = isinstance(target, RefMapSession)
    m = target.map if live else target
    if op == "remove":
        (target.remove if live else lambda k: take_out(m, k))(arg)
        return [f"removed {piece_name(arg)} from the reference (grey; 'add back' puts it back, "
                "or place it somewhere else to use it there)"]
    if op == "restore":
        (target.put_back if live else lambda k: put_back(m, k))(arg)
        return [f"put {piece_name(arg)} back in the reference, where it was measured"]
    if op == "group":
        return (target.group(list(arg), current) if live else make_group(m, list(arg)))[1]
    if op == "ungroup":
        return target.ungroup(arg) if live else ungroup(m, arg)
    if op == "origin":
        return target.set_origin(arg) if live else set_origin(m, arg)[2]
    raise ValueError(f"no such change: {op}")


def edit_map_file(path: Path, op: str, arg) -> list[str]:
    m = MarkerMap.load(path)
    lines = edit_reference(m, op, arg)
    m.save(path)
    return lines


def map_path(name: str) -> Path:
    return Path(paths.REFERENCE_MAPS) / f"{name}{SUFFIX}"


def list_maps() -> list[Path]:
    """The saved reference maps, oldest first."""
    return sorted(Path(paths.REFERENCE_MAPS).glob(f"*{SUFFIX}"), key=lambda p: p.stat().st_mtime)


def _extras(p: Path) -> dict:
    try:
        return json.loads(p.read_text()).get("extras", {})
    except (OSError, ValueError):
        return {}


def printed_maps() -> list[Path]:
    """Reference maps rooted on the printed reference board, oldest first."""
    return [p for p in list_maps() if _extras(p).get("root_source") != "board screen"]


def screen_maps(layout: str, square_mm: float) -> list[Path]:
    """Maps grown from the board screen's reference board in this layout (and square
    size), oldest first."""
    return [p for p in list_maps() if _extras(p).get("root_source") == "board screen"
            and _extras(p).get("root_layout") == layout
            and abs(float(_extras(p).get("root_square_mm", 0.0)) - square_mm) < 0.01]


def preset_loose_sizes() -> dict[int, float]:
    """The preset loose markers: ID -> side (mm), from the sheet's JSON (else the
    default sheets)."""
    meta = Path(paths.MARKERS_PRINT) / "loose_markers.json"
    if meta.exists():
        return {int(k): float(v) for k, v in json.loads(meta.read_text())["sizes_mm"].items()}
    from .markersheet import sheet_pages

    return {int(k): float(v) for k, v in sheet_pages()[1].items()}


def loose_sizes() -> dict[int, float]:
    """The loose markers in use: the preset ones and those of the included sets
    (made or imported in the Boards window, prints.include)."""
    from .prints import extra_sizes

    return {**preset_loose_sizes(), **extra_sizes()}


def catalog(sizes: dict[int, float] | None = None) -> MarkerMap:
    """Every printed piece, unplaced: the boards and the loose markers."""
    from .prints import extra_boards

    m = MarkerMap("printed")
    for spec in (*PRINTED_BOARDS, *extra_boards()):  # and the boards of the included sets
        m.add_board(spec)
    for mid, size in sorted((loose_sizes() if sizes is None else sizes).items()):
        if mid >= FIRST_LOOSE_ID:
            m.add_marker(mid, size)
    return m


def piece_name(key: str) -> str:
    if key.startswith("b:"):
        return f"{key[2:]} board"
    return f"group {key[2:]}" if key.startswith("g:") else key[1:]


def enough(mmap: MarkerMap, obs: Observation) -> bool:
    """Enough of the map in view for a pose: a board's 6+ corners, or 8+ corners from
    two or more pieces (one small marker alone can flip)."""
    seen = [(mmap.elements[k], len(idx)) for k, (idx, _) in obs.items() if k in mmap.elements]
    if any(e.kind in ("board", "group") and n >= MIN_BOARD_CORNERS for e, n in seen):
        return True
    return len(seen) >= 2 and sum(n for _, n in seen) >= MIN_POINTS


def piece_rms(mmap: MarkerMap, obs: Observation, pose: Pose, calib) -> dict[str, float]:
    """Each piece's fit (RMS px) to a map pose: how far its corners in the picture are
    from where the map puts them."""
    out = {}
    for k, (idx, px) in obs.items():
        proj, _ = cv2.projectPoints(mmap.elements[k].points(idx), cv2.Rodrigues(pose.R)[0], pose.t,
                                    calib.camera_matrix, calib.dist_coeffs)
        out[k] = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - px) ** 2, axis=1))))
    return out


def moved_mm(mmap: MarkerMap, key: str, seen: tuple, cam: Pose, calib) -> float | None:
    """How far (RMS over its corners, mm) a piece seen now is from where the map has it,
    with the camera placed by the other pieces; None if it can't be placed alone."""
    e = mmap.elements[key]
    out = [float(np.sqrt(np.mean(np.sum((e.local @ q.R.T + q.t - e.points()) ** 2, axis=1))))
           for q in (relative_pose(cam, p) for p in piece_poses(e, *seen, calib))]
    return min(out) if out else None


def locate_map(mmap: MarkerMap, obs: Observation, calib, left_out: list | None = None,
               max_px: float = 3.0, report: dict | None = None) -> Pose | None:
    """The map's pose (map -> camera) from the mapped pieces in view, if enough.

    One PnP over every piece in view: a piece whose place in the map is off (learned
    wrong, or moved since) would pull the pose, and how much depends on which others are
    in view, so covering one piece would move every point. A piece that disagrees with
    the rest (its fit, with the pose from the others alone, worse than ``max_px`` and 3x
    their own fit) is left out; its key goes into ``left_out``.

    ``report`` (a dict) gets ``moved_mm`` (left-out piece -> how far it is from where the
    map has it) and ``conflict`` (pieces that disagree when there aren't enough others
    to tell which one moved: two pieces in view)."""
    obs = {k: v for k, v in obs.items() if k in mmap.elements}
    if not enough(mmap, obs):
        return None
    pose = locate(mmap, obs, calib)
    while pose is not None and len(obs) > 1:
        if max(piece_rms(mmap, obs, pose, calib).values()) <= max_px:
            break
        # Which piece, left out, leaves the others agreeing best? (Not simply the worst
        # fitting one: a big board that moved drags the joint fit onto itself.)
        cands = []
        for k in obs:
            rest = {q: v for q, v in obs.items() if q != k}
            alt = locate(mmap, rest, calib) if enough(mmap, rest) else None
            if alt is not None:
                cands.append((max(piece_rms(mmap, rest, alt, calib).values()), k, rest, alt))
        if not cands:  # they disagree, and no part of them can place the camera alone
            if report is not None:
                report["conflict"] = sorted(obs)
            break
        cands.sort(key=lambda c: c[0])
        tie = len(obs) == 2 and len(cands) == 2 and cands[1][0] <= max_px
        if tie:  # one against one: keep the origin, else the piece with more corners
            org = origin(mmap)
            cands.sort(key=lambda c: (org not in c[2], -sum(len(v[0]) for v in c[2].values())))
        _, worst, rest, alt = cands[0]
        if piece_rms(mmap, {worst: obs[worst]}, alt, calib)[worst] <= max(max_px, 3 * alt.rms_px):
            break  # it agrees with the rest: nothing to leave out
        if left_out is not None:
            left_out.append(worst)
        if report is not None:
            report.setdefault("moved_mm", {})[worst] = moved_mm(mmap, worst, obs[worst], alt, calib)
            if tie:  # which of the two moved can't be told
                report["conflict"] = sorted(obs)
        obs, pose = rest, alt
    return pose


class RefObserver:
    """Finds a map's (or the catalogue's) pieces in a frame: its boards' corners and its
    loose markers, as an observation, plus the raw detections for drawing."""

    def __init__(self, mmap: MarkerMap, *more: MarkerMap):
        """Groups are looked up in the maps every frame (they change while running);
        markers grouped are observed as their group."""
        self.maps = (mmap, *more)
        self.boards = {e.board["name"]: BoardDetector(BoardSpec(**e.board))
                       for m in self.maps for e in m.elements.values() if e.kind == "board"}
        self.ids = {int(k[1:]) for m in self.maps for k, e in m.elements.items() if e.kind == "marker"}
        self.markers = MarkerDetector()

    def observe(self, gray, markers: dict | None = None) -> tuple[Observation, dict]:
        """``markers``: the frame's markers if already detected (shared with the wand).
        Returns the observation and the detections by piece (a board's Detection, or
        {id: corners} for a marker), for drawing."""
        obs, dets = {}, {}
        for name, det in self.boards.items():
            d = det.detect(gray)
            if d is not None and len(d) >= 4:
                obs[f"b:{name}"] = (np.asarray(d.ids, int), np.asarray(d.corners, float).reshape(-1, 2))
                dets[f"b:{name}"] = d
        found = self.markers.detect(gray) if markers is None else markers
        groups = groups_of(*self.maps)
        ids = self.ids | {i for e in groups.values() for i in e.group["ids"]}
        mk = {i: c for i, c in found.items() if i in ids}
        if mk:
            obs.update(group_obs(observe_markers(mk), groups))
            dets.update({f"m{i}": {i: c} for i, c in mk.items()})
            for gk, e in groups.items():  # drawn as one piece
                if gk in obs:
                    members = {f"m{i}" for i in e.group["ids"] if i not in e.group.get("out", [])}
                    dets[gk] = {}
                    for k in [k for k in dets if k in members]:
                        dets[gk].update(dets.pop(k))
        return obs, dets


def piece_poses(e: Element, idx: np.ndarray, px: np.ndarray, calib) -> list[Pose]:
    """Where a piece is in the camera (piece -> camera) from one view: a marker's two
    IPPE solutions (it can flip), or a board's pose."""
    obj = np.ascontiguousarray(e.local[np.asarray(idx)], np.float64)
    img = np.ascontiguousarray(px, np.float64).reshape(-1, 2)
    K, dist = calib.camera_matrix, calib.dist_coeffs
    if e.kind == "marker":
        try:
            _, rvecs, tvecs, errs = cv2.solvePnPGeneric(obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        except cv2.error:
            return []
        errs = np.ravel(errs) if errs is not None else [0.0] * len(rvecs)
        poses = [Pose(cv2.Rodrigues(r)[0], np.asarray(t, float).reshape(3), float(err), 4)
                 for r, t, err in zip(rvecs, tvecs, errs)]
        best = min(p.rms_px for p in poses) if poses else 0.0
        # The other solution counts only while it fits about as well (seen head-on it can
        # flip); clearly worse, it is the mirror image and is dropped.
        return [p for p in poses if p.rms_px <= max(3 * best, best + 0.5)]
    if len(obj) < MIN_BOARD_CORNERS:
        return []
    planar = np.linalg.svd(obj - obj.mean(0), compute_uv=False)[-1] < 1e-3 * max(1.0, float(np.ptp(obj)))
    ok, rvec, tvec = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE if planar else cv2.SOLVEPNP_SQPNP)
    if not ok:
        return []
    rvec, tvec = cv2.solvePnPRefineLM(obj, img, K, dist, rvec, tvec)
    return [Pose(cv2.Rodrigues(rvec)[0], tvec.reshape(3).astype(float), 0.0, len(obj))]


@dataclass
class RefStep:
    state: str  # "none", "moving", "holding", "one", "same", "kept"
    pose: Pose | None = None  # the map's pose in the camera, when enough of it is in view
    pieces: list[str] = field(default_factory=list)  # keys in view
    added: list[str] = field(default_factory=list)  # pieces that joined the map with this view


@dataclass
class RefMapSession:
    calib: object
    start: MarkerMap | None = None  # extend a saved map (else: just the reference board)
    sizes: dict[int, float] | None = None  # loose marker sizes (default: the printed sheets)
    min_turn: float = 8.0  # a kept view turned this much from the others is new
    still_px: float = 0.7  # corners moving less than this between frames: held still
    still_frames: int = 3
    per_piece: int = 3  # views wanted of each piece
    agree_mm: float = 5.0  # two views agree on a piece's place within this (or 20 % of a marker's side)
    min_agree: int = 2  # views that must agree before a piece joins the map
    max_link_px: float = 2.0  # a view places the camera only if the map fits this well

    exclude: set[str] = field(default_factory=set)  # pieces never to map (e.g. the board screen's boards)

    def __post_init__(self):
        self.catalog = catalog(self.sizes)
        for k in self.exclude - {ROOT}:
            self.catalog.elements.pop(k, None)
        if self.start is not None:
            self.map = self.start.copy()
        else:
            root = self.catalog.elements[ROOT]
            self.map = MarkerMap("reference", {ROOT: Element(ROOT, root.local.copy(), np.eye(3), np.zeros(3),
                                                             "board", board=dict(root.board))})
        self.views: list[Observation] = []
        # Removed pieces: corners where they were. Ignored while still there; joined again
        # if moved, or put back with put_back.
        self.removed: dict[str, np.ndarray] = removed_pieces(self.map)
        self._sync_groups()
        self.kept_R: list[np.ndarray] = []
        self.seen: dict[str, int] = {}  # piece -> kept views showing it
        self._prev: Observation | None = None
        self._still = 0

    # -- collecting --------------------------------------------------------------
    def _moved(self, obs: Observation) -> bool:
        """Did the picture move since the last frame (the corners of common pieces)?"""
        prev = self._prev
        if prev is None:
            return True
        shifts = []
        for k, (idx, px) in obs.items():
            if k not in prev:
                continue
            pidx, ppx = prev[k]
            common, a, b = np.intersect1d(idx, pidx, return_indices=True)
            if len(common):
                shifts.append(np.linalg.norm(px[a] - ppx[b], axis=1).max())
        return not shifts or max(shifts) > self.still_px

    def update(self, obs: Observation) -> RefStep:
        obs = {k: v for k, v in obs.items() if k in self.catalog.elements}
        if not obs:
            self._prev, self._still = None, 0
            return RefStep("none")
        pose = locate_map(self.map, obs, self.calib)
        for k in [k for k in obs if k in self.removed]:  # removed, still where it was: not a new piece
            if pose is None or self._at_removed_place(k, obs[k], pose):
                del obs[k]
        moving = self._moved(obs)
        self._prev = obs
        self._still = 0 if moving else self._still + 1
        keys = sorted(obs)
        if moving:
            return RefStep("moving", pose, keys)
        if self._still < self.still_frames:
            return RefStep("holding", pose, keys)
        if len(obs) < 2:
            return RefStep("one", pose, keys)
        wanted = any(self.seen.get(k, 0) < self.per_piece for k in obs)
        turned = pose is not None and (not self.kept_R or min(angle_deg(pose.R, R) for R in self.kept_R)
                                       >= self.min_turn)
        if not (wanted or turned):
            return RefStep("same", pose, keys)
        self.views.append(obs)
        if pose is not None:
            self.kept_R.append(pose.R)
        for k in obs:
            self.seen[k] = self.seen.get(k, 0) + 1
        self._still = 0
        added = self.link()
        if added:
            pose = locate_map(self.map, obs, self.calib)
        return RefStep("kept", pose, keys, added)

    # -- linking pieces into the map --------------------------------------------------
    def link(self) -> list[str]:
        """Place every piece that kept views agree on (repeated: a newly placed piece
        can place others). Returns the pieces added."""
        added = []
        while True:
            cands: dict[str, list[tuple[int, Pose]]] = {}
            for v, obs in enumerate(self.views):
                if all(k in self.map.elements for k in obs):
                    continue
                cam = locate_map(self.map, obs, self.calib)
                if cam is None or not cam.rms_px <= self.max_link_px:
                    continue
                for k, (idx, px) in obs.items():
                    if k in self.map.elements:
                        continue
                    for p in piece_poses(self.catalog.elements[k], idx, px, self.calib):
                        cands.setdefault(k, []).append((v, relative_pose(cam, p)))
            new = {}
            for k, cs in cands.items():
                p = self._agreed(k, cs)
                if p is not None and not self._still_where_removed(k, p):
                    new[k] = p
                    self.removed.pop(k, None)
            if not new:
                return added
            for k, p in new.items():
                self.map.extras.get("removed", {}).pop(k, None)  # moved and joined again
                e = self.catalog.elements[k]
                self.map.elements[k] = e.placed(p.R, p.t)
                added.append(k)

    def _agreed(self, key: str, cands: list[tuple[int, Pose]]) -> Pose | None:
        """The place most views agree on (corners within tolerance), averaged; None
        until min_agree views do."""
        e = self.catalog.elements[key]
        tol = self.agree_mm if e.kind != "marker" else max(self.agree_mm, 0.2 * e.size)
        pts = [e.local @ p.R.T + p.t for _, p in cands]
        rms = lambda a, b: float(np.sqrt(np.mean(np.sum((a - b) ** 2, axis=1))))  # noqa: E731

        def support(i: int) -> dict[int, tuple[float, Pose]]:
            """The views (closest candidate each) agreeing with candidate i."""
            out: dict[int, tuple[float, Pose]] = {}
            for (v, p), q in zip(cands, pts):
                d = rms(q, pts[i])
                if d <= tol and (v not in out or d < out[v][0]):
                    out[v] = (d, p)
            return out

        sup = [support(i) for i in range(len(cands))]
        i_best = max(range(len(cands)), key=lambda i: len(sup[i]), default=None)
        if i_best is None or len(sup[i_best]) < self.min_agree:
            return None
        best = sup[i_best]
        chosen = mean_pose([p for _, p in best.values()])
        # A tie with another place (a small marker's two solutions, seen only from one
        # side): wait for a view that tells them apart.
        c_pts = e.local @ chosen.R.T + chosen.t
        rival = max((len(sup[i]) for i in range(len(cands)) if rms(pts[i], c_pts) > tol), default=0)
        if rival >= len(best):
            return None
        return chosen

    def remove(self, key: str) -> None:
        """Take a piece out of the map (a group's marker: out of its group); its views are
        forgotten, and it rejoins only once it is seen somewhere else (moved to be used
        again)."""
        before = self._groups()
        take_out(self.map, key)
        self._changed(before)
        for obs in self.views:
            obs.pop(key, None)
        self._recount()

    def put_back(self, key: str) -> None:
        """A removed piece back where it was measured."""
        before = self._groups()
        put_back(self.map, key)
        self._changed(before)

    def group(self, keys: list[str], current: Observation | None = None) -> tuple[str, list[str]]:
        """Group markers of the map into one rigid piece (``make_group``), then measure
        where the group is from the views kept (and ``current``, the frame now): one fit
        of all its corners, much better than the members' places learned one by one."""
        before = self._groups()
        prev = self._prev
        key, lines = make_group(self.map, keys, self.sizes)
        self._changed(before)
        frames = list(self.views)
        for o in (current, prev):
            if o:
                frames.append(group_obs(split_obs(o, before), self._groups()))
        n = self.place_from(key, frames)
        if n:
            lines.append(f"  then measured from the camera's view ({n} frame{'s' if n > 1 else ''})")
        return key, lines

    def place_from(self, key: str, frames: list[Observation]) -> int:
        """Place a piece of the map from frames where the rest of the map places the
        camera (the piece itself left out of that). Returns the frames used."""
        e = self.map.elements[key]
        rest = MarkerMap(self.map.name, {k: v for k, v in self.map.elements.items() if k != key})
        cands = []
        for obs in frames:
            if key not in obs or len(obs[key][0]) < MIN_BOARD_CORNERS:
                continue
            cam = locate_map(rest, obs, self.calib)
            if cam is None or not cam.rms_px <= self.max_link_px:
                continue
            cands += [relative_pose(cam, p) for p in piece_poses(e, *obs[key], self.calib)]
        if cands:
            p = mean_pose(cands)
            self.map.elements[key] = e.placed(p.R, p.t)
        return len(cands)

    def ungroup(self, key: str) -> list[str]:
        before = self._groups()
        lines = ungroup(self.map, key)
        self.catalog.elements.pop(key, None)
        self._changed(before)
        return lines

    def set_origin(self, key: str) -> list[str]:
        """Make ``key`` the origin (the map re-expressed in its frame)."""
        R, t, lines = set_origin(self.map, key)
        self.kept_R = [K @ R.T for K in self.kept_R]  # map -> camera, in the new frame
        before = self._groups()
        self._changed(before)
        return lines

    def _groups(self) -> dict[str, Element]:
        """The groups looked for: the map's (in use or removed) and others known."""
        return groups_of(self.catalog, self.map)

    def _sync_groups(self) -> None:
        for k, e in groups_of(self.map).items():
            self.catalog.elements[k] = e

    def _changed(self, before: dict[str, Element]) -> None:
        """After grouping / removing: the kept views in terms of the pieces now."""
        self.removed = removed_pieces(self.map)
        self._sync_groups()
        after = self._groups()
        self.views = [group_obs(split_obs(v, before), after) for v in self.views]
        self._prev = None
        self._recount()

    def _recount(self) -> None:
        self.seen = {}
        for v in self.views:
            for k in v:
                self.seen[k] = self.seen.get(k, 0) + 1

    def _at_removed_place(self, key: str, seen: tuple, pose: Pose, max_px: float = 4.0) -> bool:
        """Do a removed piece's corners in view sit where it was (the map's pose now)? On
        the picture (a few px), or measured (the same test as linking: a piece learned from
        one camera position can project several px off from another)."""
        idx, px = seen
        old = self.removed[key][np.asarray(idx)]
        proj, _ = cv2.projectPoints(old, cv2.Rodrigues(pose.R)[0], pose.t, self.calib.camera_matrix,
                                    self.calib.dist_coeffs)
        if float(np.max(np.linalg.norm(proj.reshape(-1, 2) - px, axis=1))) <= max_px:
            return True
        return any(self._still_where_removed(key, relative_pose(pose, p))
                   for p in piece_poses(self.catalog.elements[key], idx, px, self.calib))

    def _still_where_removed(self, key: str, p: Pose) -> bool:
        old = self.removed.get(key)
        if old is None:
            return False
        e = self.catalog.elements[key]
        tol = self.agree_mm if e.kind != "marker" else max(self.agree_mm, 0.2 * e.size)
        return float(np.sqrt(np.mean(np.sum((e.local @ p.R.T + p.t - old) ** 2, axis=1)))) <= 2 * tol

    def coverage(self) -> tuple[list[str], list[str]]:
        """Mapped pieces with fewer views than wanted, and pieces seen but not mapped."""
        thin = [k for k in sorted(self.map.elements) if self.seen.get(k, 0) < self.per_piece]
        unlinked = [k for k in sorted(self.seen) if k not in self.map.elements]
        return thin, unlinked


# -- drawing, hints, building ------------------------------------------------------------

HINTS = {
    "none": "show the reference board (or pieces already mapped) to the camera",
    "moving": "hold still briefly",
    "holding": "hold still...",
    "one": "only one piece in view: show it together with another piece (one already mapped)",
    "same": "already have this view: move the camera (or the object) to a new angle",
}
BORDERS = {"kept": (0, 220, 0), "holding": (0, 220, 255), "same": (255, 160, 0), "one": (255, 160, 0)}


def draw_view(image: np.ndarray, session: RefMapSession, obs: Observation, state: str, scale: float = 1.0) -> None:
    """The pieces in view (blue: mapped, orange: not yet) with their names, and a
    border by state; in place, ``scale`` = picture pixels per camera pixel."""
    h, w = image.shape[:2]
    thick = max(2, w // 600)
    text = max(0.5, w / 2400)
    for k, (idx, px) in obs.items():
        color = REFERENCE_MAP_COLOR if k in session.map.elements else UNMAPPED_COLOR
        pts = np.round(np.asarray(px) * scale).astype(np.int32)
        if k.startswith("m"):
            cv2.polylines(image, [pts], True, color, thick, cv2.LINE_AA)
            at = tuple(int(v) for v in pts[0])
        elif k.startswith("g:"):  # each member's square
            for j in sorted(set(np.asarray(idx) // 4)):
                cv2.polylines(image, [pts[np.asarray(idx) // 4 == j]], True, color, thick, cv2.LINE_AA)
            at = tuple(int(v) for v in pts.mean(0))
        else:
            for q in pts:
                cv2.circle(image, tuple(int(v) for v in q), max(2, thick + 1), color, -1, cv2.LINE_AA)
            at = tuple(int(v) for v in pts.mean(0))
        cv2.putText(image, piece_name(k), at, cv2.FONT_HERSHEY_SIMPLEX, text, (0, 0, 0), thick + 2, cv2.LINE_AA)
        cv2.putText(image, piece_name(k), at, cv2.FONT_HERSHEY_SIMPLEX, text, color, thick, cv2.LINE_AA)
    border = BORDERS.get(state)
    if border:
        cv2.rectangle(image, (0, 0), (w - 1, h - 1), border, max(4, w // 100))


def build_map(session: RefMapSession, out: Path, cam_name: str) -> list[str]:
    """Bundle-adjust the kept views into the reference map (the reference board held
    still: the map stays in its frame), save it and the raw views. Returns the report."""
    out = Path(out)
    frames = [{k: v for k, v in f.items() if k in session.map.elements} for f in session.views]
    frames = [f for f in frames if len(f) >= 2]
    if len(session.map.elements) < 2:
        raise ValueError("only the reference board is mapped: show other pieces together with it")
    if len(frames) < 3:
        raise ValueError(f"only {len(frames)} views link mapped pieces: need more to build a map")
    raw = out.with_name(out.name.removesuffix(SUFFIX) + "_views.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(json.dumps({"camera": cam_name, "frames": [
        {k: {"idx": np.asarray(v[0]).tolist(), "px": np.round(v[1], 3).tolist()} for k, v in f.items()}
        for f in session.views]}))
    mmap, rep = refine(session.map, frames, session.calib, fixed=origin(session.map), align=False)
    mmap.name = out.name.removesuffix(SUFFIX)
    mmap.extras.update({"kind": "reference", "root": origin(session.map), "camera": cam_name, "views": rep.frames_used,
                        "rms_px": round(rep.rms_after, 3)})
    mmap.save(out)
    thin, unlinked = session.coverage()
    lines = [f"Reference map {mmap.name}: {len(mmap.elements)} pieces from {rep.frames_used} views "
             f"({rep.frames_dropped} unusable), {rep.iterations} iterations",
             f"  reprojection RMS {rep.rms_before:.2f} px as linked -> {rep.rms_after:.2f} px measured",
             "  piece              views   centre x / y / z (mm, reference board frame)   moved   fit"]
    for k in sorted(mmap.elements, key=piece_order):
        c = mmap.elements[k].points().mean(0)
        fit = rep.element_rms.get(k, float("nan"))
        lines.append(f"  {piece_name(k):<18} {rep.observations.get(k, 0):5d}   "
                     f"{c[0]:8.1f} {c[1]:8.1f} {c[2]:8.1f}                     "
                     f"{rep.moved_mm.get(k, 0.0):5.2f}  {fit:.2f} px" + ("  <- check it is flat and still" if fit > 1.5 else ""))
    if thin:
        lines.append(f"  few views of: {', '.join(piece_name(k) for k in thin)} (more views would firm them up)")
    if unlinked:
        lines.append(f"  NOT mapped (never seen with mapped pieces in agreeing views): "
                     f"{', '.join(piece_name(k) for k in unlinked)}")
    lines.append(f"wrote {out}")
    lines.append(f"saved the views to {raw} (raw observations)")
    return lines
