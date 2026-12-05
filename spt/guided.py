"""Guided live calibration: frames are captured automatically while the user moves
the board in front of a fixed camera.

A frame is kept only when the board is held still (corners stop moving), enough of
it is visible, and the view adds something: a part of the frame not yet covered, or
a tilt not yet seen in that part of the frame. After a few views the camera is
recalibrated on every capture; a view that fits much worse than the rest (blur,
glare) is dropped again. Calibration is "done" when enough views, frame coverage,
tilt variety and a low error are all reached.

The logic here is independent of cameras and windows so it can be tested with
synthetic frames; spt.cli runs it on a live camera.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from .boards import BoardSpec
from .calibration import CameraCalibration, calibrate
from .detect import BoardDetector, Detection


@dataclass
class GuideConfig:
    grid: tuple[int, int] = (8, 6)
    min_corners: int = 12  # of the board's inner corners
    still_px: float = 1.0  # median corner motion per frame counted as "still"
    still_frames: int = 6  # consecutive still frames before a capture
    rearm_px: float = 4.0  # motion that counts as "moved on" after a capture
    min_interval: float = 0.6  # seconds between captures
    novel_tilt_deg: float = 10.0  # tilt difference that makes a view new in a region
    calibrate_after: int = 6  # views before the first calibration
    reject_factor: float = 3.0  # drop a view whose error > factor * median (and > 1 px)
    min_views: int = 15
    target_coverage: float = 0.8
    max_rms: float = 0.6
    rational: bool = False  # 8-term distortion model, for wide lenses

    def for_stream(self, width: int, fps: float) -> "GuideConfig":
        """The same steadiness for another image width and frame rate.

        The pixel thresholds above are per frame at 1920 px wide and 30 fps (the
        webcams). Motion per frame grows with resolution and with the time between
        frames, and the hold should last the same time (6 frames = 0.2 s at 30 fps).
        """
        k = (width / 1920.0) * (30.0 / fps)
        return replace(self, still_px=self.still_px * k, rearm_px=self.rearm_px * k,
                       still_frames=max(2, round(self.still_frames * fps / 30.0)))
    min_tilt_deg: float = 20.0  # need views at least this tilted, both left/right and up/down


@dataclass
class View:
    detection: Detection
    tilt: tuple[float, float]  # (about vertical axis, about horizontal axis) degrees
    region: tuple[int, int]  # 3x3 region of the frame holding the board centre
    cells: set[tuple[int, int]] = field(default_factory=set)


@dataclass
class Step:
    """What happened with one frame, for the UI."""
    state: str  # "none", "few", "moving", "holding", "duplicate", "captured", "rejected"
    still: float = 0.0  # 0..1 progress of the hold-still count
    message: str = ""


class GuidedCalibrator:
    def __init__(self, spec: BoardSpec, image_size: tuple[int, int], config: GuideConfig | None = None):
        self.spec = spec
        self.detector = BoardDetector(spec)
        self.image_size = image_size
        self.cfg = config or GuideConfig()
        self.views: list[View] = []
        self.calibration: CameraCalibration | None = None
        self._prev: Detection | None = None
        self._still_count = 0
        self._armed = True
        self._last_capture = -1e9
        w, h = image_size
        # Rough pinhole guess for tilt estimates until a calibration exists.
        self._guess = np.array([[0.8 * w, 0, w / 2], [0, 0.8 * w, h / 2], [0, 0, 1.0]])

    # ----- per-frame -----------------------------------------------------
    def update(self, det: Detection | None, t: float) -> Step:
        cfg = self.cfg
        if det is None or len(det) < cfg.min_corners:
            self._prev, self._still_count = None, 0
            return Step("none" if det is None else "few",
                        message="show the board to the camera" if det is None else "more of the board in view")
        motion = self._motion(det)
        self._prev = det
        if motion is None or motion > cfg.still_px:
            self._still_count = 0
            if motion is not None and motion > cfg.rearm_px:
                self._armed = True
            return Step("moving")
        self._still_count += 1
        progress = min(1.0, self._still_count / cfg.still_frames)
        if self._still_count < cfg.still_frames:
            return Step("holding", progress, "hold still")
        if not self._armed or t - self._last_capture < cfg.min_interval:
            return Step("duplicate", 1.0, "captured - move to a new spot or angle")
        view = self._make_view(det)
        if not self._is_new(view):
            self._armed = False
            return Step("duplicate", 1.0, "already have this view - move or tilt the board")
        self._armed = False
        self._last_capture = t
        self.views.append(view)
        if len(self.views) >= cfg.calibrate_after:
            rejected = self._recalibrate()
            if rejected:
                return Step("rejected", 1.0, "that view was blurry or glared - dropped")
        return Step("captured", 1.0, "captured")

    def _motion(self, det: Detection) -> float | None:
        if self._prev is None:
            return None
        common, a, b = np.intersect1d(self._prev.ids, det.ids, return_indices=True)
        if len(common) < 4:
            return None
        return float(np.median(np.linalg.norm(self._prev.corners[a] - det.corners[b], axis=1)))

    # ----- views ---------------------------------------------------------
    def _cells(self, pts: np.ndarray) -> set[tuple[int, int]]:
        gx, gy = self.cfg.grid
        w, h = self.image_size
        xs = np.clip((pts[:, 0] / w * gx).astype(int), 0, gx - 1)
        ys = np.clip((pts[:, 1] / h * gy).astype(int), 0, gy - 1)
        return set(zip(xs.tolist(), ys.tolist()))

    def _make_view(self, det: Detection) -> View:
        obj, img = self.detector.match(det)
        K = self.calibration.camera_matrix if self.calibration else self._guess
        dist = self.calibration.dist_coeffs if self.calibration else np.zeros(5)
        ok, rvec, _ = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE)
        R, _ = cv2.Rodrigues(rvec)
        n = R[:, 2]  # board normal in camera coordinates
        tilt = (float(np.degrees(np.arctan2(n[0], n[2]))), float(np.degrees(np.arctan2(n[1], n[2]))))
        w, h = self.image_size
        cx, cy = det.corners.mean(axis=0)
        region = (min(2, int(cx / w * 3)), min(2, int(cy / h * 3)))
        return View(det, tilt, region, self._cells(det.corners))

    def _is_new(self, view: View) -> bool:
        if view.cells - self.covered_cells:
            return True
        for other in self.views:
            if other.region == view.region and max(
                abs(other.tilt[0] - view.tilt[0]), abs(other.tilt[1] - view.tilt[1])
            ) < self.cfg.novel_tilt_deg:
                return False
        return True

    def _recalibrate(self) -> bool:
        """Calibrate on all views; drop the newest if it fits much worse. True if dropped."""
        calib = self._run_calibration()
        errors = [v["error_px"] for v in calib.views]
        median = float(np.median(errors))
        if errors[-1] > max(1.0, self.cfg.reject_factor * median) and len(self.views) > self.cfg.calibrate_after:
            self.views.pop()
            self.calibration = self._run_calibration()
            return True
        self.calibration = calib
        return False

    def _run_calibration(self) -> CameraCalibration:
        named = [(f"view{i:02d}", v.detection) for i, v in enumerate(self.views)]
        return calibrate(named, self.spec, self.image_size, rational=self.cfg.rational, min_corners=self.cfg.min_corners)

    # ----- progress ------------------------------------------------------
    @property
    def covered_cells(self) -> set[tuple[int, int]]:
        cells: set[tuple[int, int]] = set()
        for v in self.views:
            cells |= v.cells
        return cells

    @property
    def coverage(self) -> float:
        gx, gy = self.cfg.grid
        return len(self.covered_cells) / (gx * gy)

    @property
    def tilt_range(self) -> tuple[float, float]:
        """Largest absolute tilt seen about each axis."""
        if not self.views:
            return 0.0, 0.0
        return (max(abs(v.tilt[0]) for v in self.views), max(abs(v.tilt[1]) for v in self.views))

    @property
    def rms(self) -> float | None:
        return self.calibration.rms_px if self.calibration else None

    def done(self) -> bool:
        cfg = self.cfg
        tx, ty = self.tilt_range
        return (
            len(self.views) >= cfg.min_views
            and self.coverage >= cfg.target_coverage
            and tx >= cfg.min_tilt_deg and ty >= cfg.min_tilt_deg
            and self.rms is not None and self.rms <= cfg.max_rms
        )

    def hint(self) -> str:
        cfg = self.cfg
        if self.coverage < cfg.target_coverage:
            return "move the board over the RED cells"
        tx, ty = self.tilt_range
        if tx < cfg.min_tilt_deg:
            return "turn the board more to the left / right"
        if ty < cfg.min_tilt_deg:
            return "tilt the board more forward / back"
        if self.rms is not None and self.rms > cfg.max_rms:
            return "error is high - hold steadier, avoid glare"
        if len(self.views) < cfg.min_views:
            return "keep going: new spots and angles"
        return "DONE - press q to save (or keep adding views)"


# -- shared by the calibrate-live command and the UI's Calibrate camera job ------------------

STATE_COLORS = {"captured": (0, 220, 0), "holding": (0, 220, 255), "rejected": (0, 0, 255),
                "duplicate": (255, 160, 0), "none": (0, 0, 200), "few": (0, 0, 200)}


def draw_guide(image: np.ndarray, guide: GuidedCalibrator, det, step: Step, scale: float = 1.0) -> None:
    """In place on the camera picture (`scale` = picture pixels per camera pixel): the
    coverage grid (red = still needed), the board corners and a border by state with
    the hold-still progress."""
    h, w = image.shape[:2]
    gx, gy = guide.cfg.grid
    covered = guide.covered_cells
    tint = image.copy()
    for cx in range(gx):
        for cy in range(gy):
            if (cx, cy) not in covered:
                p0 = (round(cx * w / gx), round(cy * h / gy))
                p1 = (round((cx + 1) * w / gx), round((cy + 1) * h / gy))
                cv2.rectangle(tint, p0, p1, (0, 0, 255), -1)
    image[:] = cv2.addWeighted(tint, 0.25, image, 0.75, 0)
    for cx in range(1, gx):
        cv2.line(image, (round(cx * w / gx), 0), (round(cx * w / gx), h), (200, 200, 200), 1)
    for cy in range(1, gy):
        cv2.line(image, (0, round(cy * h / gy)), (w, round(cy * h / gy)), (200, 200, 200), 1)
    if det is not None:  # plain dots: id labels would come out mirrored
        r = max(2, w // 300)
        for x, y in det.corners:
            cv2.circle(image, (round(x * scale), round(y * scale)), r, (0, 255, 0), -1, cv2.LINE_AA)
    color = STATE_COLORS.get(step.state)
    if color:
        thick = max(4, w // 100)
        cv2.rectangle(image, (0, 0), (w - 1, h - 1), color, thick)
        if step.state == "holding":  # hold-still progress bar along the bottom
            cv2.rectangle(image, (0, h - thick * 2), (round(w * step.still), h), color, -1)


def status_line(guide: GuidedCalibrator) -> str:
    cfg = guide.cfg
    rms = "-" if guide.rms is None else f"{guide.rms:.2f} px"
    tx, ty = guide.tilt_range
    return (f"views {len(guide.views)}/{cfg.min_views}   coverage {guide.coverage:.0%} (need {cfg.target_coverage:.0%})   "
            f"tilt L/R {tx:.0f} F/B {ty:.0f} deg (need {cfg.min_tilt_deg:.0f})   RMS {rms}")


def rms_verdict(rms: float) -> str:
    if rms < 0.5:
        return "(good)"
    if rms < 1.0:
        return "(usable; check focus, flatness, motion blur)"
    return "(poor: focus changed, board not flat, or blurry photos?)"


def calibration_lines(calib: CameraCalibration, spec: BoardSpec, size, skipped: list, elapsed: float) -> list[str]:
    """The calibration report (as `calibrate` and `calibrate-live` print it)."""
    K = calib.camera_matrix
    std = calib.std_intrinsics
    lines = [f"Calibration ({spec.name} board, square {spec.square_mm:g} mm), {elapsed:.1f} s",
             f"  image size      {size[0]} x {size[1]}",
             f"  views used      {len(calib.views)}   skipped {len(skipped)}"]
    lines += [f"    - {name}: {why}" for name, why in skipped]
    lines += [
        f"  RMS error       {calib.rms_px:.3f} px   {rms_verdict(calib.rms_px)}",
        f"  fx, fy          {K[0, 0]:.1f} +/- {std.get('fx', 0):.1f},  {K[1, 1]:.1f} +/- {std.get('fy', 0):.1f} px",
        f"  cx, cy          {K[0, 2]:.1f} +/- {std.get('cx', 0):.1f},  {K[1, 2]:.1f} +/- {std.get('cy', 0):.1f} px",
        f"  distortion      {np.array2string(calib.dist_coeffs, precision=4, suppress_small=True)}",
        f"  frame coverage  {calib.coverage:.0%}   "
        + ("(good)" if calib.coverage >= 0.7 else "(add photos with the board near the edges/corners of the frame)")]
    worst = sorted(calib.views, key=lambda v: -v["error_px"])[:5]
    lines.append("  worst views     " + ", ".join(f"{v['file']} {v['error_px']:.2f}px" for v in worst))
    if calib.coverage < 0.5:
        lines += ["", "  WARNING: corners cover under half of the frame, so the lens distortion is",
                  "  unreliable near the edges (low RMS does not mean a good calibration).",
                  "  Retake with the board in every part of the frame, especially the corners."]
    return lines


def safe_name(name: str) -> str:
    """A camera name as a file name: 'NexiGo N930E FHD Webcam' -> 'nexigo_n930e_fhd_webcam'."""
    return "".join(ch if ch.isalnum() else "_" for ch in name).strip("_").lower()


def save_guided(guide: GuidedCalibrator, frames: list, size, out, frames_dir, camera: dict,
                phone: bool) -> list[str]:
    """Save the calibration (an older file at `out` moves to old/) and the raw
    observations: the accepted frames (webcam) or the phone's detections, so it can
    be redone offline. `camera` goes into the file (name, size, fourcc, and for a
    phone lens its role, zoom, lenses and focus). Returns the report lines."""
    import json
    import shutil
    import time
    from pathlib import Path

    calib = guide.calibration
    if calib is None:
        raise ValueError(f"only {len(guide.views)} views captured; need at least {guide.cfg.calibrate_after}. "
                         "Nothing saved.")
    # A view is only ever dropped in the step that captured it (and its frame is never
    # stored), so frames and views correspond one to one.
    assert len(frames) == len(guide.views)
    out, frames_dir = Path(out), Path(frames_dir)
    spec = guide.spec
    frames_dir.mkdir(parents=True, exist_ok=True)
    if phone:  # the phone's detections are the raw observations
        views = [{"view": i, "ids": d.ids.tolist(), "corners": d.corners.round(3).tolist()} for i, d in enumerate(frames)]
        (frames_dir / "views.json").write_text(json.dumps(
            {"camera": camera.get("name"), "role": camera.get("role"), "size": list(size), "board": spec.name,
             "square_mm": spec.square_mm, "views": views}, indent=1))
    else:
        for i, image in enumerate(frames):
            cv2.imwrite(str(frames_dir / f"view{i:02d}.png"), image)
    calib.camera = dict(camera)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = calibration_lines(calib, spec, size, [], 0.0)
    lines.append(f"  done criteria   {'met' if guide.done() else 'NOT met (saved anyway)'}")
    if out.exists():  # keep the one it replaces
        old = out.parent / "old" / f"{out.name.removesuffix('.calib.json')}_{time.strftime('%Y%m%d_%H%M%S')}.calib.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(out), str(old))
        lines.append(f"  the previous calibration moved to {old}")
    calib.save(out)
    lines.append(f"wrote {out}")
    lines.append(f"saved {len(frames)} {'detections' if phone else 'frames'} to {frames_dir}"
                 + ("" if phone else f" (python -m spt calibrate {frames_dir} redoes it offline)"))
    return lines


def calibration_camera(live, cam_name: str, size, phone: bool) -> dict:
    """What a new calibration records about its camera."""
    camera = {"name": live.name if phone else cam_name, "width": size[0], "height": size[1], "fourcc": live.fourcc}
    if phone:
        camera["role"] = live.role
        # The phone crops physical streams by session (zoom, which lenses run): a
        # calibration holds only for the same session.
        camera["zoom"] = live.zoom
        camera["session_lenses"] = [live.lens]
        if live.focus_d is not None:  # the calibration holds at this focus only
            camera["focus_d"] = round(float(live.focus_d), 4)
    return camera
