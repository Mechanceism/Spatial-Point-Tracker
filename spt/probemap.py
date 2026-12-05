"""Collecting views of a printed prism probe for its marker map.

A view is kept when the probe is held still, shows at least two faces (so faces get
linked to each other), and is turned at least ``min_turn`` degrees from every view
kept so far. Coverage: every face needs several views, and every pair of
neighbouring faces must be seen together at least once, or the map can't tie them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .markermap import MarkerMap, Observation, locate, observe_markers, refine
from .pose import Pose


def angle_deg(Ra: np.ndarray, Rb: np.ndarray) -> float:
    cos = (np.trace(Ra.T @ Rb) - 1) / 2
    return float(np.degrees(np.arccos(np.clip(cos, -1.0, 1.0))))


@dataclass
class ProbeStep:
    state: str  # "none", "moving", "holding", "same", "kept"
    pose: Pose | None = None
    faces: list[int] = field(default_factory=list)


@dataclass
class ProbeMapSession:
    design: object  # spt.prism.PrismDesign
    start: MarkerMap
    calib: object
    min_turn: float = 8.0
    still_mm: float = 1.5
    still_deg: float = 1.0
    still_frames: int = 3
    views_per_face: int = 6

    def __post_init__(self):
        self.frames: list[Observation] = []
        self.kept_R: list[np.ndarray] = []
        self.seen: dict[int, int] = {}
        self.pairs: set[tuple[int, int]] = set()
        self._prev: Pose | None = None
        self._still = 0
        self._ids = set(self.design.ids)

    def face_of(self, marker_id: int) -> int:
        return (marker_id - self.design.first_id) // self.design.per_face

    def update(self, markers: dict[int, np.ndarray]) -> ProbeStep:
        markers = {i: c for i, c in markers.items() if i in self._ids}
        obs = observe_markers(markers)
        pose = locate(self.start, obs, self.calib) if len(markers) >= 2 else None
        if pose is None:
            self._prev, self._still = None, 0
            return ProbeStep("none")
        prev = self._prev
        moving = prev is None or np.linalg.norm(pose.t - prev.t) > self.still_mm or angle_deg(pose.R, prev.R) > self.still_deg
        self._prev = pose
        self._still = 0 if moving else self._still + 1
        faces = sorted({self.face_of(i) for i in markers})
        if moving:
            return ProbeStep("moving", pose, faces)
        if self._still < self.still_frames:
            return ProbeStep("holding", pose, faces)
        if len(faces) < 2:
            return ProbeStep("holding", pose, faces)
        if self.kept_R and min(angle_deg(pose.R, R) for R in self.kept_R) < self.min_turn:
            return ProbeStep("same", pose, faces)
        self.frames.append(obs)
        self.kept_R.append(pose.R)
        for i in markers:
            self.seen[i] = self.seen.get(i, 0) + 1
        n = self.design.sides
        for a in faces:
            if (a + 1) % n in faces:
                self.pairs.add((a, (a + 1) % n))
        self._still = 0
        return ProbeStep("kept", pose, faces)

    def coverage(self) -> tuple[list[int], list[tuple[int, int]]]:
        """Faces still short of views, and neighbouring faces never seen together."""
        d = self.design
        weak = [k for k in range(d.sides)
                if min(self.seen.get(d.marker_id(k, j), 0) for j in range(d.per_face)) < self.views_per_face]
        missing = [(k, (k + 1) % d.sides) for k in range(d.sides) if (k, (k + 1) % d.sides) not in self.pairs]
        return weak, missing

    def enough(self, views: int) -> bool:
        weak, missing = self.coverage()
        return not weak and not missing and len(self.frames) >= views


# -- shared by the map-probe command and the UI's Map probe job ------------------------------

HINTS = {
    "none": "show at least two faces (turn the probe so an edge points at the camera)",
    "moving": "hold still briefly",
    "holding": "hold still...",
    "same": "already have this view - turn the probe",
}
BORDERS = {"kept": (0, 220, 0), "holding": (0, 220, 255), "same": (255, 160, 0)}


def draw_view(image: np.ndarray, session: "ProbeMapSession", markers: dict, state: str, scale: float = 1.0) -> None:
    """Markers (green once their face has enough views, else orange) with IDs, and a
    border by state; in place, `scale` = picture pixels per camera pixel."""
    import cv2

    h, w = image.shape[:2]
    for i, c in markers.items():
        color = (0, 220, 0) if session.seen.get(i, 0) >= session.views_per_face else (0, 200, 255)
        pts = np.round(np.asarray(c) * scale).astype(np.int32)
        cv2.polylines(image, [pts], True, color, max(2, w // 600), cv2.LINE_AA)
        cv2.putText(image, str(i), tuple(pts[0]), cv2.FONT_HERSHEY_SIMPLEX, max(0.5, w / 2400), color,
                    max(1, w // 1200), cv2.LINE_AA)
    border = BORDERS.get(state)
    if border:
        cv2.rectangle(image, (0, 0), (w - 1, h - 1), border, max(4, w // 100))


def status_lines(session: "ProbeMapSession", views: int, markers_now: int, pose) -> list[str]:
    weak, missing = session.coverage()
    line1 = f"views {len(session.frames)} (aim {views})   markers now {markers_now}" + (
        f"   fit {pose.rms_px:.2f} px" if pose is not None else "")
    line2 = ("faces needing views: " + (", ".join(map(str, weak)) or "none") +
             "   neighbours never seen together: " + (", ".join(f"{a}-{b}" for a, b in missing) or "none"))
    return [line1, line2]


def build_map(session: "ProbeMapSession", out, cam_name: str) -> list[str]:
    """Bundle-adjust the kept views into the probe's map, save it (keeping a tip that
    was pivoted against an earlier map) and the raw views. Returns the report lines."""
    import json
    from pathlib import Path

    out = Path(out)
    frames = session.frames
    if len(frames) < 6:
        raise ValueError(f"only {len(frames)} views: need more to build a map")
    design = session.design
    raw = out.with_name(out.stem + "_views.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(json.dumps({"design": design.name, "camera": cam_name, "frames": [
        {k: {"idx": v[0].tolist(), "px": np.round(v[1], 3).tolist()} for k, v in f.items()} for f in frames]}))
    mmap, rep = refine(session.start, frames, session.calib)
    mmap.extras.update({"camera": cam_name, "views": rep.frames_used, "rms_px": round(rep.rms_after, 3)})
    # A tip pivoted against an earlier map of this probe: keep it (both maps sit on the
    # design frame by a best fit, so it moves very little), but say so.
    old_tip = mmap.extras.get("tip")
    if old_tip is None and out.exists():
        old_tip = json.loads(out.read_text()).get("extras", {}).get("tip")
        if old_tip is not None:
            mmap.extras["tip"] = old_tip
    mmap.save(out)
    weak, missing = session.coverage()
    lines = [f"Marker map for {design.name}: {rep.frames_used} views ({rep.frames_dropped} unusable), "
             f"{rep.iterations} iterations",
             f"  reprojection RMS  {rep.rms_before:.2f} px with the nominal layout -> {rep.rms_after:.2f} px measured",
             "  marker   views   moved from nominal   fit"]
    for k in sorted(mmap.elements, key=lambda k: int(k[1:])):
        lines.append(f"  {k:>6}   {rep.observations.get(k, 0):5d}   {rep.moved_mm[k]:8.2f} mm        "
                     f"{rep.element_rms.get(k, float('nan')):.2f} px")
    if weak or missing:
        lines.append(f"  WARNING: thin coverage (faces {weak}, neighbour pairs {missing}): more views would firm it up")
    lines.append(f"wrote {out}")
    lines.append(f"saved the views to {raw} (raw observations)")
    if old_tip is not None and old_tip.get("offset") is not None:
        lines.append(f"  kept the tip from the earlier map {old_tip['offset']}: pivot again to be sure")
    return lines
