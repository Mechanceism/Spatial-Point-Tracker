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
                        refine)
from .pose import Pose, mean_pose, relative_pose
from .probemap import angle_deg

ROOT = "b:reference"  # the map's origin: the printed reference board
SUFFIX = ".refmap.json"
PRINTED_BOARDS = (REFERENCE, TARGET)
MIN_POINTS = 8  # corners for a pose from a map: two markers, or a board's 6+ corners (below)
MIN_BOARD_CORNERS = 6
REFERENCE_MAP_COLOR = (255, 120, 0)  # BGR blue: mapped pieces (the reference board's colour)
UNMAPPED_COLOR = (0, 160, 255)  # BGR orange: seen, not in the map yet


def root_map(square_mm: float, name: str = "reference") -> MarkerMap:
    """A map of just the reference board (its square size as measured / shown)."""
    m = MarkerMap(name, extras={"kind": "reference", "root": ROOT})
    m.add_board(REFERENCE.scaled(square_mm))
    return m


def pieces_info(mmap: MarkerMap) -> list[dict]:
    """The pieces of a map for the page: key, name, kind, size, centre (mm, the
    reference board's frame); the origin first."""
    out = []
    for k in sorted(mmap.elements, key=lambda k: (k != ROOT, not k.startswith("b:"),
                                                  k[2:] if k.startswith("b:") else f"{int(k[1:]):06d}")):
        e = mmap.elements[k]
        size = e.size if e.kind == "marker" else e.board["square_mm"]
        out.append({"key": k, "name": piece_name(k), "kind": e.kind, "origin": k == ROOT,
                    "size": f"{size:g} mm" + (" squares" if e.kind == "board" else ""),
                    "xyz": [round(float(v), 1) for v in e.points().mean(0)]})
    for k, corners in sorted(removed_pieces(mmap).items()):
        e = mmap.extras["removed"][k]
        size = e["size"] if e["kind"] == "marker" else e["board"]["square_mm"]
        out.append({"key": k, "name": piece_name(k), "kind": e["kind"], "origin": False, "removed": True,
                    "size": f"{size:g} mm" + (" squares" if e["kind"] == "board" else ""),
                    "xyz": [round(float(v), 1) for v in corners.mean(0)]})
    return out


def take_out(m: MarkerMap, key: str) -> None:
    """Take a piece out of a map, keeping where it was (extras "removed": it can be put
    back, and it is ignored while it stays there). Not the reference board: the origin."""
    if key == ROOT:
        raise ValueError("the reference board is the origin: it can't be removed")
    if key not in m.elements:
        raise ValueError(f"{piece_name(key)} is not in the reference")
    m.extras.setdefault("removed", {})[key] = m.element_json(key)
    del m.elements[key]


def put_back(m: MarkerMap, key: str) -> None:
    """A removed piece back where it was measured."""
    removed = m.extras.get("removed", {})
    if key not in removed:
        raise ValueError(f"{piece_name(key)} was not removed from this reference")
    m.add_element_json(key, removed.pop(key))


def removed_pieces(m: MarkerMap) -> dict[str, np.ndarray]:
    """Removed pieces: key -> corners (map frame) where they were."""
    out = {}
    for k, e in m.extras.get("removed", {}).items():
        out[k] = MarkerMap().add_element_json(k, e).points()
    return out


def remove_piece(path: Path, key: str) -> None:
    """Take a piece out of a saved map (kept as removed: it can be put back)."""
    m = MarkerMap.load(path)
    take_out(m, key)
    m.save(path)


def restore_piece(path: Path, key: str) -> None:
    m = MarkerMap.load(path)
    put_back(m, key)
    m.save(path)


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


def loose_sizes() -> dict[int, float]:
    """The printed loose markers: ID -> side (mm), from the sheet's JSON (else the
    default sheets)."""
    meta = Path(paths.MARKERS_PRINT) / "loose_markers.json"
    if meta.exists():
        return {int(k): float(v) for k, v in json.loads(meta.read_text())["sizes_mm"].items()}
    from .markersheet import sheet_pages

    return {int(k): float(v) for k, v in sheet_pages()[1].items()}


def catalog(sizes: dict[int, float] | None = None) -> MarkerMap:
    """Every printed piece, unplaced: the boards and the loose markers."""
    m = MarkerMap("printed")
    for spec in PRINTED_BOARDS:
        m.add_board(spec)
    for mid, size in sorted((loose_sizes() if sizes is None else sizes).items()):
        if mid >= FIRST_LOOSE_ID:
            m.add_marker(mid, size)
    return m


def piece_name(key: str) -> str:
    return f"{key[2:]} board" if key.startswith("b:") else key[1:]


def enough(mmap: MarkerMap, obs: Observation) -> bool:
    """Enough of the map in view for a pose: a board's 6+ corners, or 8+ corners from
    two or more pieces (one small marker alone can flip)."""
    seen = [(mmap.elements[k], len(idx)) for k, (idx, _) in obs.items() if k in mmap.elements]
    if any(e.kind == "board" and n >= MIN_BOARD_CORNERS for e, n in seen):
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


def locate_map(mmap: MarkerMap, obs: Observation, calib, left_out: list | None = None,
               max_px: float = 3.0) -> Pose | None:
    """The map's pose (map -> camera) from the mapped pieces in view, if enough.

    One PnP over every piece in view: a piece whose place in the map is off (learned
    wrong, or moved since) would pull the pose, and how much depends on which others are
    in view, so covering one piece would move every point. A piece that disagrees with
    the rest (its fit, with the pose from the others alone, worse than ``max_px`` and 3x
    their own fit) is left out; its key goes into ``left_out``."""
    obs = {k: v for k, v in obs.items() if k in mmap.elements}
    if not enough(mmap, obs):
        return None
    pose = locate(mmap, obs, calib)
    while pose is not None and len(obs) > 1:
        res = piece_rms(mmap, obs, pose, calib)
        worst = max(res, key=res.get)
        if res[worst] <= max_px:
            break
        rest = {k: v for k, v in obs.items() if k != worst}
        alt = locate(mmap, rest, calib) if enough(mmap, rest) else None
        if alt is None or piece_rms(mmap, {worst: obs[worst]}, alt, calib)[worst] <= max(max_px, 3 * alt.rms_px):
            break  # the rest can't place the camera alone, or it agrees with them
        if left_out is not None:
            left_out.append(worst)
        obs, pose = rest, alt
    return pose


class RefObserver:
    """Finds a map's (or the catalogue's) pieces in a frame: its boards' corners and its
    loose markers, as an observation, plus the raw detections for drawing."""

    def __init__(self, mmap: MarkerMap):
        self.boards = {e.board["name"]: BoardDetector(BoardSpec(**e.board))
                       for e in mmap.elements.values() if e.kind == "board"}
        self.ids = {int(k[1:]) for k, e in mmap.elements.items() if e.kind == "marker"}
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
        mk = {i: c for i, c in found.items() if i in self.ids}
        if mk:
            obs.update(observe_markers(mk))
            dets.update({f"m{i}": {i: c} for i, c in mk.items()})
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
    ok, rvec, tvec = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE)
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
                self.map.elements[k] = Element(k, e.local.copy(), p.R, p.t, e.kind, e.size,
                                               None if e.board is None else dict(e.board))
                added.append(k)

    def _agreed(self, key: str, cands: list[tuple[int, Pose]]) -> Pose | None:
        """The place most views agree on (corners within tolerance), averaged; None
        until min_agree views do."""
        e = self.catalog.elements[key]
        tol = self.agree_mm if e.kind == "board" else max(self.agree_mm, 0.2 * e.size)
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
        """Take a piece out of the map; its views are forgotten, and it rejoins only once
        it is seen somewhere else (moved to be used again)."""
        corners = self.map.elements[key].points() if key in self.map.elements else None
        take_out(self.map, key)
        self.removed[key] = corners
        for obs in self.views:
            obs.pop(key, None)
        self.seen.pop(key, None)

    def put_back(self, key: str) -> None:
        """A removed piece back where it was measured."""
        put_back(self.map, key)
        self.removed.pop(key, None)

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
        tol = self.agree_mm if e.kind == "board" else max(self.agree_mm, 0.2 * e.size)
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
    mmap, rep = refine(session.map, frames, session.calib, fixed=ROOT, align=False)
    mmap.name = out.name.removesuffix(SUFFIX)
    mmap.extras.update({"kind": "reference", "root": ROOT, "camera": cam_name, "views": rep.frames_used,
                        "rms_px": round(rep.rms_after, 3)})
    mmap.save(out)
    thin, unlinked = session.coverage()
    lines = [f"Reference map {mmap.name}: {len(mmap.elements)} pieces from {rep.frames_used} views "
             f"({rep.frames_dropped} unusable), {rep.iterations} iterations",
             f"  reprojection RMS {rep.rms_before:.2f} px as linked -> {rep.rms_after:.2f} px measured",
             "  piece              views   centre x / y / z (mm, reference board frame)   moved   fit"]
    for k in sorted(mmap.elements, key=lambda k: (not k.startswith("b:"), k[2:] if k.startswith("b:") else int(k[1:]))):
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
