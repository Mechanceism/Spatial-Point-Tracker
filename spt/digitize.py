"""Digitizing: the probe tip in the reference frame, captured when held still.

Every frame where both the reference board and the probe board are found gives one
tip position in the reference frame:  tip_ref = inverse(ref) * probe * tip.
When the last N tip positions stay within a small spread, they are averaged into a
captured point. The tip must then move away before the next capture. With known
targets (e.g. crosshairs on a screen), each point is matched to the nearest target
and its error is reported.

The probe is a board probe or a map probe (spt.probe.ProbeTracker). For a ball tip the
tip is the ball centre, so on a touch target it sits one radius in front of the
surface (towards the camera, -z in the reference frame); target errors are measured
from that expected centre.
"""

from __future__ import annotations

import csv
import time
from collections import deque
from pathlib import Path
from dataclasses import dataclass, field

import cv2
import numpy as np

from .boards import BoardSpec
from .calibration import CameraCalibration
from .detect import BoardDetector
from .pose import MIN_POSE_CORNERS, Pose, estimate_pose, interpolate_pose, pose_row, relative_pose, turn_deg
from .markermap import MarkerMap
from .probe import REFERENCE_COLOR, WAND_COLOR, AnyProbe, ProbeTracker, draw_detection
from .refmap import RefObserver, locate_map


CAMERA = Pose(np.eye(3), np.zeros(3))
NEW_PIECE_COLOR = (0, 160, 255)  # BGR orange: a printed piece seen, not in the reference (yet)
REMOVED_COLOR = (150, 150, 150)  # grey: a piece removed from the reference
LEFT_OUT_COLOR = (40, 40, 230)  # red: in the reference but disagreeing with the others in view (left out)


@dataclass
class TipSample:
    frame: str
    tip: np.ndarray  # reference frame, mm
    ref: Pose
    probe: Pose
    filled: bool = False  # the board wasn't seen in this frame: its pose interpolated across the gap


@dataclass
class CapturedPoint:
    number: int
    samples: list[TipSample]
    target: str | None = None
    target_xyz: np.ndarray | None = None
    label: str | None = None  # a project's point name

    @property
    def name(self) -> str:
        return self.label or self.target or f"P{self.number}"

    @property
    def xyz(self) -> np.ndarray:
        return np.mean([s.tip for s in self.samples], axis=0)

    @property
    def spread(self) -> float:
        p = np.array([s.tip for s in self.samples])
        return float(np.sqrt(np.mean(np.sum((p - p.mean(axis=0)) ** 2, axis=1))))

    @property
    def error(self) -> np.ndarray | None:
        return None if self.target_xyz is None else self.xyz - self.target_xyz


@dataclass
class DigitizeStep:
    state: str  # "none", "moving", "holding", "captured", "move", "tracking", "gap" (missed a moment)
    sample: TipSample | None = None
    reason: str = ""
    progress: float = 0.0
    point: CapturedPoint | None = None
    nearest: tuple[str, float] | None = None  # nearest target and distance (mm)


@dataclass
class DigitizeSession:
    calib: CameraCalibration
    reference: BoardSpec
    probe: AnyProbe
    targets: dict[str, np.ndarray] = field(default_factory=dict)
    frames_per_point: int = 15
    still_mm: float = 1.5  # RMS spread of the window that counts as held still
    jump_mm: float = 4.0  # a sample this far from the window mean restarts the window
    rearm_mm: float = 10.0  # move this far from the last point before the next capture
    snap_mm: float = 15.0  # a point within this of a target is matched to it
    max_rms_px: float = 1.0  # the reference board's fit (ChArUco corners: ~0.2 px)
    max_map_rms_px: float = 2.0  # a reference map's (pieces on paper are flat to ~0.5 mm: ~1 px at 0.6 m)
    max_probe_rms_px: float = 2.0  # the wand's (marker corners on a printed prism: ~0.8 px, more when moving)
    auto_capture: bool = True  # holding still captures a point (else only capture_now)
    min_probe_points: int = MIN_POSE_CORNERS  # board corners, or marker corners for a map probe
    camera_frame: bool = False  # measure in the camera's own frame (no reference board; the camera must not move)
    # A flicker: the board or the wand missed (or fitted badly) for up to max_gap_s keeps
    # the point's frames; when both are seen again, each frame in the gap where the wand
    # was seen is filled in with the board's pose interpolated between before and after
    # (if the board moved less than gap_mm / gap_deg across the gap).
    ref_map: MarkerMap | None = None  # a reference map (printed boards + loose markers): measured from it
    ref_pieces: MarkerMap | None = None  # the pieces to look for (default the map's): more, to learn new ones
    max_gap_s: float = 0.5
    gap_mm: float = 5.0
    gap_deg: float = 2.0
    samples: list[tuple[int, TipSample]] = field(default_factory=list)  # (point number or 0, sample)
    points: list[CapturedPoint] = field(default_factory=list)

    def __post_init__(self):
        if self.probe.tip.offset is None:
            raise ValueError("the probe tip is not calibrated (run pivot first)")
        self.tip_offset = np.asarray(self.probe.tip.offset, dtype=np.float64)
        self.ref_detector = BoardDetector(self.reference)
        # The pieces looked for: the map's, and more to learn; groups are read live from both.
        self.ref_observer = (RefObserver(*[m for m in (self.ref_pieces, self.ref_map) if m is not None])
                             if self.ref_map is not None else None)
        self.last_obs: dict | None = None  # the pieces seen in the last frame (reference map mode)
        self.tracker = ProbeTracker(self.probe)
        tip = self.probe.tip
        # Where the tip (ball centre) should be when it touches each target.
        lift = np.array([0.0, 0.0, -tip.radius_mm]) if tip.kind == "ball" else np.zeros(3)
        self.expected = {n: np.asarray(t, np.float64) + lift for n, t in self.targets.items()}
        self.last_detections = (None, None)
        self.last_ref: Pose | None = None  # the reference board in the last frame (for the overlay)
        self.last_probe: Pose | None = None  # the wand in the last frame (its tip is drawn from it)
        self._window: deque[TipSample] = deque(maxlen=self.frames_per_point)
        self._armed = True
        self._last_full: tuple[float, Pose] | None = None  # time and board pose of the last frame with both
        self._gap: list[tuple[str, float, Pose | None]] = []  # frames since then: (name, time, wand pose or None)
        self.filled_frames = 0  # frames kept by filling a gap in
        self.left_out: list[str] = []  # reference pieces in view that disagreed with the others (last frame)
        self.fit_report: dict = {}  # how far they were off (moved_mm), and pieces that disagree, undecided (conflict)

    def _observe(self, gray: np.ndarray) -> tuple[Pose | None, Pose | None, str]:
        """The board's and the wand's poses in a frame (None when not found or fitted
        worse than the limit) and what is wrong, if anything."""
        if self.ref_observer is not None and not self.camera_frame:
            markers = self.ref_observer.markers.detect(gray)  # once, for the map and the wand
            obs, ref_det = self.ref_observer.observe(gray, markers)
            self.last_obs = obs
            probe_det = self.tracker.detect(gray, markers)
            self.left_out, self.fit_report = [], {}
            ref = locate_map(self.ref_map, obs, self.calib, self.left_out, report=self.fit_report)
        else:
            ref_det = None if self.camera_frame else self.ref_detector.detect(gray)
            probe_det = self.tracker.detect(gray)
            ref = CAMERA if self.camera_frame else estimate_pose(self.ref_detector, ref_det, self.calib)
        self.last_detections = (ref_det, probe_det)
        probe = self.tracker.pose(probe_det, self.calib, self.min_probe_points)
        self.last_ref, self.last_probe = ref, probe
        why = "reference board not found" if ref is None else "probe not found" if probe is None else ""
        for label, limit in (("reference board", self.ref_limit_px), ("wand", self.max_probe_rms_px)):
            pose = ref if label == "reference board" else probe
            if pose is not None and not pose.rms_px <= limit:  # (NaN fails too)
                why = why or f"{label} fit {pose.rms_px:.2f} px (limit {limit:g}) - glare or blur?"
                if label == "reference board":
                    ref = None
                else:
                    probe = None
        return ref, probe, why

    @property
    def ref_limit_px(self) -> float:
        """The reference's fit limit: a board's, or a map's (several pieces)."""
        return self.max_map_rms_px if self.ref_observer is not None and not self.camera_frame else self.max_rms_px

    def locate(self, name: str, gray: np.ndarray) -> tuple[TipSample | None, str]:
        ref, probe, why = self._observe(gray)
        if ref is None or probe is None:
            return None, why
        return TipSample(name, relative_pose(ref, probe).apply(self.tip_offset), ref, probe), ""

    def reframed(self, R: np.ndarray, t: np.ndarray) -> None:
        """The reference's frame changed (a new origin: X_new = R X_old + t): the frames
        being collected were measured in the old one, so they start again; the screen's
        touch targets move with it."""
        self._window.clear()
        self._last_full, self._gap = None, []
        self.last_ref = None
        self.targets = {n: R @ np.asarray(v, float) + t for n, v in self.targets.items()}
        self.expected = {n: R @ np.asarray(v, float) + t for n, v in self.expected.items()}

    def _fill_gap(self, t: float, ref: Pose) -> list[TipSample]:
        """The gap's frames where the wand was seen, with the board's pose interpolated
        between before the gap and now (nothing if the board moved too much across it)."""
        gap, self._gap = self._gap, []
        if not gap or self._last_full is None:
            return []
        t0, ref0 = self._last_full
        if np.linalg.norm(ref.t - ref0.t) > self.gap_mm or turn_deg(ref0, ref) > self.gap_deg:
            return []
        out = []
        for name, tg, probe in gap:
            if probe is None:  # the wand itself wasn't seen: nothing was measured in that frame
                continue
            board = interpolate_pose(ref0, ref, (tg - t0) / (t - t0) if t > t0 else 1.0)
            out.append(TipSample(name, relative_pose(board, probe).apply(self.tip_offset), board, probe, filled=True))
        self.filled_frames += len(out)
        return out

    def nearest_target(self, xyz: np.ndarray) -> tuple[str, float] | None:
        if not self.targets:
            return None
        # Distance in the screen plane (x, y): the tip touches the glass, a little in
        # front of the pixels, so z would only add a constant.
        name, d = min(((n, float(np.linalg.norm((xyz - t)[:2]))) for n, t in self.targets.items()), key=lambda v: v[1])
        return name, d

    def update(self, name: str, gray: np.ndarray, t: float | None = None) -> DigitizeStep:
        """One frame (``t``: its time in seconds, default now)."""
        t = time.perf_counter() if t is None else t
        ref, probe, why = self._observe(gray)
        if ref is None or probe is None:
            if self._last_full is not None and t - self._last_full[0] <= self.max_gap_s:
                self._gap.append((name, t, probe))  # a flicker, maybe: filled in when both are back
                return DigitizeStep("gap", reason=why)
            self._gap.clear()
            self._last_full = None
            self._window.clear()
            return DigitizeStep("none", reason=why)
        filled = self._fill_gap(t, ref)
        self._last_full = (t, ref)
        sample = TipSample(name, relative_pose(ref, probe).apply(self.tip_offset), ref, probe)
        steps = [self._take(s) for s in filled] + [self._take(sample)]
        step = steps[-1]
        caught = [s for s in steps[:-1] if s.state == "captured"]
        if caught and step.state != "captured":  # captured within the filled frames
            step = DigitizeStep("captured", sample, 1.0, point=caught[-1].point, nearest=step.nearest)
        return step

    def _take(self, sample: TipSample) -> DigitizeStep:
        nearest = self.nearest_target(sample.tip)
        if not self._armed and np.linalg.norm(sample.tip - self.points[-1].xyz) > self.rearm_mm:
            self._armed = True
        if self._window and np.linalg.norm(sample.tip - np.mean([s.tip for s in self._window], axis=0)) > self.jump_mm:
            self._window.clear()
        self._window.append(sample)
        if not self.auto_capture:  # only Add point records; the window is what it averages
            self.samples.append((0, sample))
            return DigitizeStep("tracking", sample, nearest=nearest)
        if not self._armed:
            self.samples.append((0, sample))
            return DigitizeStep("move", sample, reason="captured - move to the next point", nearest=nearest)
        if len(self._window) < self.frames_per_point:
            self.samples.append((0, sample))
            state = "holding" if len(self._window) > 1 else "moving"
            return DigitizeStep(state, sample, progress=len(self._window) / self.frames_per_point, nearest=nearest)
        window = list(self._window)
        p = np.array([s.tip for s in window])
        if np.sqrt(np.mean(np.sum((p - p.mean(axis=0)) ** 2, axis=1))) > self.still_mm:
            self._window.popleft()
            self.samples.append((0, sample))
            return DigitizeStep("holding", sample, progress=0.9, reason="hold steadier", nearest=nearest)
        point = CapturedPoint(len(self.points) + 1, window)
        near = self.nearest_target(point.xyz)
        if near is not None and near[1] <= self.snap_mm:
            point.target, point.target_xyz = near[0], self.expected[near[0]]
        self.points.append(point)
        # Tag the window's samples (the last len(window) - 1 logged ones plus this one).
        n = len(window) - 1
        if n:
            self.samples[-n:] = [(point.number, s) for _, s in self.samples[-n:]]
        self.samples.append((point.number, sample))
        self._window.clear()
        self._armed = False
        return DigitizeStep("captured", sample, progress=1.0, point=point, nearest=nearest)

    def capture_now(self) -> CapturedPoint | None:
        """Capture the tip where it is now, without waiting to hold still: the average of
        the frames since it last moved (up to frames_per_point). None if the tip isn't
        located in the latest frame."""
        window = [s for s in self._window if np.all(np.isfinite(s.tip))]
        if not window:
            return None
        point = CapturedPoint(len(self.points) + 1, window)
        near = self.nearest_target(point.xyz)
        if near is not None and near[1] <= self.snap_mm:
            point.target, point.target_xyz = near[0], self.expected[near[0]]
        self.points.append(point)
        used = {id(s) for s in window}
        self.samples = [(point.number if id(s) in used else n, s) for n, s in self.samples]
        self._window.clear()
        self._armed = False
        return point

    def undo(self) -> CapturedPoint | None:
        """Drop the last captured point (a bad touch). Its frames stay in the raw log,
        untagged, and capturing is re-armed."""
        if not self.points:
            return None
        point = self.points.pop()
        self.samples = [(0 if n == point.number else n, s) for n, s in self.samples]
        self._window.clear()
        self._armed = True
        return point

    def summary(self) -> dict:
        matched = [p for p in self.points if p.error is not None]
        out: dict = {"points": len(self.points), "matched": len(matched)}
        if matched:
            e = np.array([p.error for p in matched])
            out["xy_rms"] = float(np.sqrt(np.mean(np.sum(e[:, :2] ** 2, axis=1))))
            out["z_mean"] = float(e[:, 2].mean())
            out["z_std"] = float(e[:, 2].std(ddof=1)) if len(e) > 1 else 0.0
            out["rms_3d"] = float(np.sqrt(np.mean(np.sum(e**2, axis=1))))
            ez = e.copy()
            ez[:, 2] -= out["z_mean"]  # remove the common glass offset
            out["rms_3d_offset_removed"] = float(np.sqrt(np.mean(np.sum(ez**2, axis=1))))
            out["worst_xy"] = float(np.max(np.linalg.norm(e[:, :2], axis=1)))
        return out


# -- shared by the digitize command and the UI's Digitize job --------------------------------

HINTS = {
    "none": "show the reference board and the probe to the camera",
    "moving": "touch a point and hold still",
    "holding": "hold still...",
    "move": "move to the next point",
    "tracking": "the tip is found: press Add point to record a point where it is",
    "gap": "lost sight for a moment...",
}
STATE_COLORS = {"captured": (0, 220, 0), "holding": (0, 220, 255), "none": (0, 0, 200), "move": (255, 160, 0),
                "tracking": (200, 200, 0)}


MISSING = {
    "reference board not found": "the reference board isn't in view: show it to the camera "
                                 "(printed, or the board screen); points are measured from it",
    "probe not found": "the wand isn't in view: show its markers to the camera",
}


def hint(step: DigitizeStep) -> str:
    if step.state == "holding" and step.reason:
        return step.reason
    if step.state == "none" and step.reason:
        return MISSING.get(step.reason, step.reason)
    return HINTS.get(step.state, "")


def captured_text(p: CapturedPoint) -> str:
    text = f"captured {p.name}: x {p.xyz[0]:.1f}  y {p.xyz[1]:.1f}  z {p.xyz[2]:.1f} mm (spread {p.spread:.2f})"
    if p.error is not None:
        text += f"   error xy {np.linalg.norm(p.error[:2]):.2f}  z {p.error[2]:+.2f} mm"
    return text


def status_lines(session: DigitizeSession, step: DigitizeStep) -> list[str]:
    """The tip now (and the nearest target), then the points so far."""
    if step.sample is not None:
        t = step.sample.tip
        line1 = f"tip  x {t[0]:7.1f}  y {t[1]:7.1f}  z {t[2]:6.1f} mm"
        if step.nearest:
            line1 += f"     nearest {step.nearest[0]}: {step.nearest[1]:.1f} mm"
    else:
        line1 = f"tip: {step.reason}"
    s = session.summary()
    line2 = f"points {s['points']}"
    if "xy_rms" in s:
        line2 += f"   on targets {s['matched']}: error xy RMS {s['xy_rms']:.2f} mm, z mean {s['z_mean']:+.2f} sd {s['z_std']:.2f}"
    return [line1, line2]


POINT_COLOR = (255, 255, 0)  # BGR cyan: captured points
CURRENT_COLOR = (0, 220, 255)  # yellow: the point being captured again
SELECTED_COLOR = (255, 90, 255)  # pink: points selected in the list (Ctrl / Shift click)
LINE_COLOR = (60, 170, 255)  # orange: line groups, their points joined in order
TIP_COLOR = (0, 0, 255)  # red: the wand's tip


def _project_cam(calib: CameraCalibration, cam: list) -> list[tuple[float, float] | None]:
    """Camera-frame points to camera pixels (None behind the camera)."""
    if not len(cam):
        return []
    cam = np.asarray(cam, np.float64).reshape(-1, 3)
    px, _ = cv2.projectPoints(cam, np.zeros(3), np.zeros(3), calib.camera_matrix, calib.dist_coeffs)
    return [None if c[2] <= 1.0 else (float(q[0]), float(q[1])) for c, q in zip(cam, px.reshape(-1, 2))]


def _project(calib: CameraCalibration, ref: Pose, xyz: list) -> list[tuple[float, float] | None]:
    """Reference-frame points to camera pixels (None behind the camera)."""
    return _project_cam(calib, [ref.apply(p) for p in xyz])


POINT_RADIUS_MM = 4.0  # a point is drawn as a ball this size, so nearer points look bigger


def point_radius_px(calib: CameraCalibration, depth_mm: float, radius_mm: float = POINT_RADIUS_MM) -> float:
    """How big (camera pixels) a ball of radius_mm looks depth_mm from the camera."""
    return float(calib.camera_matrix[0, 0]) * radius_mm / depth_mm


# How points are drawn (the page's View menu; sizes are radii in camera-picture pixels).
POINT_STYLE = {"size_mode": "perspective",  # "perspective": a ball of ball_mm at its distance; "fixed": fixed_px
               "ball_mm": POINT_RADIUS_MM, "fixed_px": 10.0, "min_px": 2.0, "max_px": 80.0,
               "labels": True, "label_scale": 1.0}
STYLE_LIMITS = {"ball_mm": (0.5, 50.0), "fixed_px": (1.0, 100.0), "min_px": (0.0, 100.0), "max_px": (1.0, 300.0),
                "label_scale": (0.3, 3.0)}


def clean_style(values: dict, base: dict | None = None) -> dict:
    """The point-style keys of ``values`` checked and clamped, over ``base`` (default
    POINT_STYLE): unknown keys and bad values are ignored."""
    out = dict(POINT_STYLE if base is None else base)
    for k, v in values.items():
        if k == "size_mode" and v in ("perspective", "fixed"):
            out[k] = v
        elif k == "labels":
            out[k] = bool(v)
        elif k in STYLE_LIMITS:
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if np.isfinite(f):
                lo, hi = STYLE_LIMITS[k]
                out[k] = min(max(f, lo), hi)
    out["max_px"] = max(out["max_px"], out["min_px"])
    return out


def draw_points(image: np.ndarray, calib: CameraCalibration, ref: Pose,
                points: list[tuple[str, np.ndarray, bool]], scale: float = 1.0,
                style: dict | None = None, selected=()) -> list[tuple[str, float, float, float]]:
    """The points (name, reference-frame xyz, current) where they are in space: cyan
    balls (yellow: the point being captured again) with their names. ``style`` (the View
    menu, POINT_STYLE keys): in perspective each is a ball of ball_mm at its real distance
    (half as big at twice the distance), else fixed_px; either way kept between min_px and
    max_px. Farther ones are drawn first, so nearer ones cover them. Returns where each
    was drawn (name, x, y, radius in picture pixels), nearest last (for clicking them)."""
    st = clean_style(style or {})
    text = max(0.45, image.shape[1] / 1900) * st["label_scale"]
    cam = [ref.apply(p[1]) for p in points]
    drawn = [(c[2], name, current, q) for (name, _, current), c, q in zip(points, cam, _project_cam(calib, cam))
             if q is not None]
    out = []
    for depth, name, current, q in sorted(drawn, key=lambda d: -d[0]):
        at = (round(q[0] * scale), round(q[1] * scale))
        r_cam = (point_radius_px(calib, depth, st["ball_mm"]) if st["size_mode"] == "perspective"
                 else st["fixed_px"])
        r = max(1, int(round(min(max(r_cam, st["min_px"]), st["max_px"]) * scale)))
        color = CURRENT_COLOR if current else SELECTED_COLOR if name in selected else POINT_COLOR
        cv2.circle(image, at, r + 1, (0, 0, 0), -1, cv2.LINE_AA)
        cv2.circle(image, at, r, color, -1, cv2.LINE_AA)
        if st["labels"]:
            _label(image, name, (at[0] + r + 3, at[1] - r), color, text)
        out.append((name, float(at[0]), float(at[1]), float(r)))
    return out


def draw_lines(image: np.ndarray, calib: CameraCalibration, ref: Pose,
               lines: list[tuple[str, np.ndarray]], scale: float = 1.0) -> None:
    """Line groups (group, polyline in the reference frame, mm) drawn where they are in
    space: orange, with a dark edge; a piece behind the camera is left out."""
    if not lines:
        return
    thick = max(1, int(round(image.shape[1] / 900)))
    for _, poly in lines:
        cam = [ref.apply(q) for q in np.asarray(poly, float).reshape(-1, 3)]
        q = _project_cam(calib, cam)
        runs, run = [], []
        for x in q:
            if x is None:
                if len(run) > 1:
                    runs.append(run)
                run = []
            else:
                run.append((round(x[0] * scale), round(x[1] * scale)))
        if len(run) > 1:
            runs.append(run)
        for run in runs:
            pts = np.array(run, np.int32).reshape(-1, 1, 2)
            cv2.polylines(image, [pts], False, (0, 0, 0), thick + 2, cv2.LINE_AA)
            cv2.polylines(image, [pts], False, LINE_COLOR, thick, cv2.LINE_AA)


def _label(image: np.ndarray, text: str, at: tuple[int, int], color: tuple, size: float) -> None:
    for c, t in (((0, 0, 0), 3), (color, 1)):  # dark edge, so it reads on any background
        cv2.putText(image, text, at, cv2.FONT_HERSHEY_SIMPLEX, size, c, t, cv2.LINE_AA)


def draw(image: np.ndarray, session: DigitizeSession, step: DigitizeStep, scale: float = 1.0,
         points: list[tuple[str, np.ndarray, bool]] | None = None, show_points: bool = True,
         show_tip: bool = True, ref_pose: Pose | None = None, probe_pose: Pose | None = None,
         style: dict | None = None, selected=(), lines=None) -> list[tuple[str, float, float, float]]:
    """Draw on the camera picture (in place; `scale` = picture pixels per camera pixel):
    reference board (blue) and wand (green) markers, targets (magenta crosses, should sit on
    the screen's crosshairs), the overlay - the captured points where they are in space
    (cyan, named; `points` = (name, reference xyz, current), default the session's;
    needs the reference board) and the wand's tip (red crosshair; needs only the wand) -
    and a border by state with the hold-still progress. ``ref_pose`` / ``probe_pose``:
    steadied poses to place the overlay with (default the latest frame's); ``lines``: line
    groups drawn under the points (``draw_lines``). Returns where the points were drawn
    (``draw_points``)."""
    calib = session.calib
    h, w = image.shape[:2]
    dot = max(3, w // 320)
    text = max(0.45, w / 1900)
    ref_det, probe_det = session.last_detections
    if isinstance(ref_det, dict) and session.ref_map is not None:  # a reference map: pieces by status
        removed = session.ref_map.extras.get("removed", {})
        for k, d in ref_det.items():
            color = (LEFT_OUT_COLOR if k in session.left_out else
                     REFERENCE_COLOR if k in session.ref_map.elements else
                     REMOVED_COLOR if k in removed else NEW_PIECE_COLOR)
            draw_detection(image, d, color, scale)
    else:
        draw_detection(image, ref_det, REFERENCE_COLOR, scale)
    draw_detection(image, probe_det, WAND_COLOR, scale)
    ref = ref_pose or (step.sample.ref if step.sample is not None else session.last_ref)
    if ref is not None and session.targets:
        for q in _project(calib, ref, list(session.targets.values())):
            if q is not None:
                cv2.drawMarker(image, (round(q[0] * scale), round(q[1] * scale)), (255, 0, 255), cv2.MARKER_CROSS,
                               dot * 6, max(1, dot // 2))
    drawn = []
    if ref is not None and show_points:
        if points is None:
            points = [(p.name, p.xyz, False) for p in session.points]
        draw_lines(image, calib, ref, lines, scale)
        drawn = draw_points(image, calib, ref, points, scale, style, selected)
    probe = probe_pose or (step.sample.probe if step.sample is not None else session.last_probe)
    if probe is not None and show_tip:
        q = _project_cam(calib, [probe.apply(session.tip_offset)])[0]
        if q is not None:
            at = (round(q[0] * scale), round(q[1] * scale))
            cv2.circle(image, at, dot * 3, TIP_COLOR, max(2, dot // 2 + 1), cv2.LINE_AA)
            cv2.drawMarker(image, at, TIP_COLOR, cv2.MARKER_CROSS, dot * 10, max(1, dot // 2), cv2.LINE_AA)
            _label(image, "tip", (at[0] + dot * 4, at[1] + dot * 5), TIP_COLOR, text)
    color = STATE_COLORS.get(step.state)
    if color:
        thick = max(4, w // 100)
        cv2.rectangle(image, (0, 0), (w - 1, h - 1), color, thick)
        if step.state == "holding":
            cv2.rectangle(image, (0, h - thick * 2), (round(w * step.progress), h), color, -1)
    return drawn


def save_points(session: DigitizeSession, points_csv: Path, frames_csv: Path) -> None:
    """The points (one row each) and every frame averaged into them (tip and both poses)."""
    points_csv = Path(points_csv)
    points_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(points_csv, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["name", "x_mm", "y_mm", "z_mm", "spread_mm", "frames", "target", "err_x", "err_y", "err_z"])
        for p in session.points:
            e = p.error if p.error is not None else [None] * 3
            wr.writerow([p.name, *np.round(p.xyz, 4), round(p.spread, 4), len(p.samples), p.target or "",
                         *[None if v is None else round(float(v), 4) for v in e]])
    with open(frames_csv, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["point", "frame", "tip_x", "tip_y", "tip_z",
                     "ref_rx", "ref_ry", "ref_rz", "ref_tx", "ref_ty", "ref_tz", "ref_rms_px", "ref_corners",
                     "probe_rx", "probe_ry", "probe_rz", "probe_tx", "probe_ty", "probe_tz", "probe_rms_px", "probe_corners",
                     "board"])
        for n, smp in session.samples:
            wr.writerow([n, smp.frame, *np.round(smp.tip, 4), *pose_row(smp.ref), *pose_row(smp.probe),
                         "interpolated" if smp.filled else "seen"])


def summary_lines(session: DigitizeSession, points_csv: Path, frames_csv: Path) -> list[str]:
    probe = session.probe
    s = session.summary()
    lines = [f"Digitized {s['points']} points (tip from pivot: residual {probe.tip.rms_mm} mm)"]
    if probe.tip.kind == "ball":
        lines.append(f"  ball tip: points are the ball centre (radius {probe.tip.radius_mm:g} mm); target errors are "
                     "from the expected centre, one radius in front of the surface")
    if "xy_rms" in s:
        lines += [f"  on targets        {s['matched']}",
                  f"  error in plane    RMS {s['xy_rms']:.2f} mm, worst {s['worst_xy']:.2f} mm",
                  f"  error in depth    mean {s['z_mean']:+.2f} mm (glass above the pixels + bias), sd {s['z_std']:.2f} mm",
                  f"  3D RMS            {s['rms_3d']:.2f} mm ({s['rms_3d_offset_removed']:.2f} mm with the mean depth offset removed)",
                  "", "  point   err x   err y   err z   spread"]
        for p in session.points:
            if p.error is not None:
                lines.append(f"  {p.name:5}  {p.error[0]:+6.2f}  {p.error[1]:+6.2f}  {p.error[2]:+6.2f}   {p.spread:5.2f}")
    lines.append(f"wrote {points_csv} and {frames_csv}")
    return lines
