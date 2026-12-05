"""A live pivot calibration: the logic shared by ``python -m spt pivot`` and the UI.

Feed it each camera's frames (``add``); it tracks the probe, takes a sample when the
probe has turned enough since the last one, solves the pivot as samples come in
(spt.pivot.solve_pivot_robust, one pivot per camera, shared tip), flags a lifted
ball, and says when the goal is met. ``draw`` puts the detections, pivot and tip on a
camera's picture; ``save`` writes the tip into the probe file and the raw samples.

Thread-safe: the UI calls ``add`` from each camera's own thread.
"""

from __future__ import annotations

import csv
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from . import paths
from .calibration import CameraCalibration
from .pivot import PivotResult, solve_pivot, solve_pivot_robust
from .pose import Pose
from .probe import MapProbe, ProbeTracker


@dataclass
class PivotConfig:
    samples: int = 60  # samples needed
    spread: float = 25.0  # tilt needed (deg), twist excluded
    max_residual: float = 1.0  # residual goal (mm)
    min_step: float = 1.0  # min rotation between samples (deg)
    max_turn: float = 3.0  # max rotation per frame (deg), against blur
    min_corners: int = 8
    lift_mm: float = 2.0  # tip this far from the pivot = ball lifted, not sampled
    lift_after: int = 30  # samples a camera needs before the lift check starts
    max_rms: float = 1.0  # reject poses whose fit is worse (px)


@dataclass
class PivotCam:
    """One camera watching the pivot."""
    index: int
    label: str
    calib: CameraCalibration
    phone: bool = False
    prev: Pose | None = None
    state: str = "none"  # none / fast / ok / sample / lifted
    lifted_mm: float = 0.0
    det: object = None
    pose: Pose | None = None


STATE_COLORS = {"sample": (0, 220, 0), "ok": (0, 220, 255), "fast": (0, 140, 255), "none": (0, 0, 200),
                "lifted": (255, 0, 255)}
LEGEND = "red circle = estimated tip   magenta cross = pivot   magenta border = ball lifted"


def angle_deg(Ra: np.ndarray, Rb: np.ndarray) -> float:
    return float(np.degrees(np.arccos(np.clip((np.trace(Ra.T @ Rb) - 1) / 2, -1.0, 1.0))))


class PivotSession:
    def __init__(self, probe, cameras: list[PivotCam], cfg: PivotConfig | None = None,
                 beep: Callable[[int, int], None] | None = None):
        if not cameras:
            raise ValueError("the pivot needs at least one calibrated camera")
        self.probe = probe
        self.cfg = cfg or PivotConfig()
        self.cams = {c.index: c for c in cameras}
        self.beep = beep or (lambda freq, ms: None)
        # One tracker per camera: cameras are fed from their own threads.
        self._trackers = {c.index: ProbeTracker(probe) for c in cameras}
        self.lock = threading.RLock()
        self.poses: list[Pose] = []
        self.groups: list[int] = []
        self.observed: list[dict] = []  # raw detections of the sampled poses, to re-solve later
        self.result: PivotResult | None = None
        self.keep: list[int] = []
        self.done = False
        self.lifted_frames = 0
        self._unsolved = 0

    # -- feeding ----------------------------------------------------------------------------
    def add(self, index: int, frame_number: int, data) -> str:
        """One frame from camera `index` (grayscale image or the phone's detections).
        Returns the camera's state."""
        cam = self.cams[index]
        tracker = self._trackers[index]
        cfg = self.cfg
        det = tracker.detect(data)
        pose = tracker.pose(det, cam.calib, cfg.min_corners)
        with self.lock:
            cam.det, cam.pose = det, pose
            was_lifted = cam.state == "lifted"
            cam.state = "none"
            if pose is not None and pose.rms_px <= cfg.max_rms:
                turn = 999.0 if cam.prev is None else angle_deg(cam.prev.R, pose.R)
                cam.state = "fast" if turn > cfg.max_turn else "ok"
                # Ball lifted / tip slipped: once this camera's pivot is known, a pose that
                # puts the tip far from it is not sampled.
                r = self.result
                known = r is not None and r.groups is not None and int(np.sum(r.groups == index)) >= cfg.lift_after
                cam.lifted_mm = r.offset(pose, index) if known else 0.0
                if known and cam.lifted_mm > cfg.lift_mm:
                    cam.state = "lifted"
                    self.lifted_frames += 1
                    if not was_lifted:
                        self.beep(500, 120)
                elif cam.state == "ok":
                    mine = [p for p, g in zip(self.poses, self.groups) if g == index][-5:]
                    if not mine or min(angle_deg(p.R, pose.R) for p in mine) >= cfg.min_step:
                        self.poses.append(pose)
                        self.groups.append(index)
                        self.observed.append({"camera": index, "frame": frame_number, **tracker.raw(det)})
                        cam.state = "sample"
                        self._unsolved += 1
            cam.prev = pose
            if len(self.poses) >= 6 and self._unsolved >= 3:
                self.result, self.keep = solve_pivot_robust(self.poses, groups=self.groups)
                self._unsolved = 0
            r = self.result
            done = (r is not None and len(self.keep) >= cfg.samples and r.tilt_deg >= cfg.spread
                    and r.rms_mm <= cfg.max_residual)
            if done and not self.done:
                self.beep(1800, 300)
            self.done = self.done or done
            return cam.state

    # -- what to show ----------------------------------------------------------------------------
    def hint(self) -> str:
        with self.lock:
            cams = list(self.cams.values())
            lifted = [c for c in cams if c.state == "lifted"]
            states = [c.state for c in cams]
            if lifted:
                return (f"BALL LIFTED ({max(c.lifted_mm for c in lifted):.1f} mm from the pivot) - "
                        "press it back into the hole")
            if self.done:
                return "DONE - save (the red circle should sit on the tip)"
            if all(s == "none" for s in states):
                return "show the probe to the camera" + ("s" if len(cams) > 1 else "")
            if "fast" in states:
                return "slower"
            return "keep tilting around the tip: left, right, forward, back (no need to twist)"

    def status_lines(self) -> list[str]:
        """Samples, tilt, residual and tip; then per camera when there are several."""
        cfg = self.cfg
        with self.lock:
            r, keep = self.result, self.keep
            if r is None:
                return [f"samples {len(self.poses)} - need 6 to start"]
            t = r.tip
            lines = [f"samples {len(keep)}/{cfg.samples}   tilt {r.tilt_deg:.0f}/{cfg.spread:.0f} deg   "
                     f"residual RMS {r.rms_mm:.2f} mm (goal {cfg.max_residual:g})   tip x {t[0]:.1f} y {t[1]:.1f} z {t[2]:.1f}"]
            if len(self.cams) > 1:
                per = r.camera_rms()
                lines.append("   ".join(f"{c.label}: {int(np.sum(r.groups == c.index))} samples, "
                                        f"{per.get(c.index, float('nan')):.2f} mm" for c in self.cams.values()))
            return lines

    def numbers(self) -> dict:
        """For the UI: the goal's numbers and each camera's state."""
        cfg = self.cfg
        with self.lock:
            r = self.result
            out = {"samples": f"{len(self.keep) if r else len(self.poses)} / {cfg.samples}",
                   "tilt": "-" if r is None else f"{r.tilt_deg:.0f} / {cfg.spread:.0f} deg",
                   "residual": "-" if r is None else f"{r.rms_mm:.2f} mm (goal {cfg.max_residual:g})",
                   "tip": "-" if r is None else "x {:.1f}  y {:.1f}  z {:.1f} mm".format(*r.tip)}
            per = r.camera_rms() if r is not None and r.groups is not None else {}
            for c in self.cams.values():
                n = 0 if r is None or r.groups is None else int(np.sum(r.groups == c.index))
                line = f"{c.state}, {n} samples" + (f", {per[c.index]:.2f} mm" if c.index in per else "")
                if c.state == "lifted":
                    line += f", lifted {c.lifted_mm:.1f} mm"
                out[c.label] = line
            if self.lifted_frames:
                out["ball lifted"] = f"{self.lifted_frames} frames skipped"
            return out

    def draw(self, index: int, image: np.ndarray, scale: float = 1.0) -> None:
        """Draw on camera `index`'s picture (in place; `scale` = picture pixels per
        camera pixel): probe points, pivot, estimated tip, and a border by state."""
        cam = self.cams[index]
        with self.lock:
            det, pose, state, r = cam.det, cam.pose, cam.state, self.result
        h, w = image.shape[:2]
        dot = max(2, w // 480)
        for x, y in self._trackers[index].pixels(det):
            cv2.circle(image, (round(x * scale), round(y * scale)), dot, (0, 255, 0), -1, cv2.LINE_AA)
        if r is not None and pose is not None and index in r.pivots:
            K, dist = cam.calib.camera_matrix, cam.calib.dist_coeffs
            piv, _ = cv2.projectPoints(r.pivots[index].reshape(1, 3), np.zeros(3), np.zeros(3), K, dist)
            tip, _ = cv2.projectPoints(pose.apply(r.tip).reshape(1, 3), np.zeros(3), np.zeros(3), K, dist)
            cv2.drawMarker(image, tuple(np.round(piv.ravel() * scale).astype(int)), (255, 0, 255), cv2.MARKER_CROSS,
                           dot * 10, max(2, dot // 2))
            cv2.circle(image, tuple(np.round(tip.ravel() * scale).astype(int)), dot * 3, (0, 0, 255), max(2, dot),
                       cv2.LINE_AA)
        cv2.rectangle(image, (0, 0), (w - 1, h - 1), STATE_COLORS[state], max(4, w // 100))

    # -- saving --------------------------------------------------------------------------------
    def save(self, probe_path: str | Path, calib_paths: list[str], tip: str | None = None,
             ball_radius_mm: float = 5.0) -> list[str]:
        """Solve once more, write the tip into the probe file and the raw samples (CSV
        of poses, JSON of detections). Returns the summary lines."""
        with self.lock:
            poses, groups, observed = list(self.poses), list(self.groups), list(self.observed)
        if len(poses) < 6:
            raise ValueError("not enough samples, nothing saved")
        result, keep = solve_pivot_robust(poses, groups=groups)
        probe = self.probe
        stamp = time.strftime("%Y%m%d_%H%M%S")
        raw = paths.measurement("pivot", f"pivot_{probe.name}_{stamp}.csv")
        raw.parent.mkdir(parents=True, exist_ok=True)
        kept = set(keep)
        with open(raw, "w", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["sample", "rx", "ry", "rz", "tx", "ty", "tz", "rms_px", "corners", "kept", "camera"])
            for i, p in enumerate(poses):
                wr.writerow([i, *pose_row(p), int(i in kept), groups[i]])
        raw_obs = raw.with_suffix(".json")
        cams = list(self.cams.values())
        raw_obs.write_text(json.dumps({"probe": str(probe_path), "cameras": [c.label for c in cams],
                                       "calibs": [str(p) for p in calib_paths],
                                       "kept": sorted(kept), "samples": observed}))
        if tip:
            probe.tip.kind = tip
            probe.tip.radius_mm = ball_radius_mm if tip == "ball" else 0.0
        probe.tip.offset = [round(float(v), 4) for v in result.tip]
        probe.tip.rms_mm = round(result.rms_mm, 4)
        probe.tip.samples = len(keep)
        probe.save(probe_path)

        lines = [f"Pivot calibration: {len(keep)} of {len(poses)} samples used, tilt {result.tilt_deg:.0f} deg "
                 f"(rotation incl. twist {result.spread_deg:.0f} deg)",
                 f"  tip (probe frame)  x {result.tip[0]:.2f}  y {result.tip[1]:.2f}  z {result.tip[2]:.2f} mm"
                 + (f"   (ball centre, radius {probe.tip.radius_mm:g} mm)" if probe.tip.kind == "ball" else ""),
                 f"  residual           RMS {result.rms_mm:.2f} mm, worst {result.residuals.max():.2f} mm"]
        if len(cams) > 1:
            per = result.camera_rms()
            for c in cams:
                n = int(np.sum(result.groups == c.index))
                lines.append(f"    {c.label:24} {n:4d} samples, residual RMS {per.get(c.index, float('nan')):.2f} mm")
            for c in cams:  # what each camera alone would have said
                mine = [poses[i] for i in keep if groups[i] == c.index]
                if len(mine) >= 6:
                    alone = solve_pivot(mine).tip
                    d = alone - result.tip
                    lines.append(f"    {c.label:24} alone: tip {np.round(alone, 2)} (differs by {np.linalg.norm(d):.2f} mm)")
        if self.lifted_frames:
            lines.append(f"  ball lifted        {self.lifted_frames} frames skipped "
                         f"(more than {self.cfg.lift_mm:g} mm from the pivot)")
        if probe.tip.guess:
            d = result.tip - np.array(probe.tip.guess)
            what = "design tip" if isinstance(probe, MapProbe) else "hand guess"
            lines.append(f"  vs {what:15} dx {d[0]:+.1f}  dy {d[1]:+.1f}  dz {d[2]:+.1f} mm")
            if isinstance(probe, MapProbe) and float(np.dot(result.tip, probe.tip.guess)) < 0:
                lines.append("  note: the tip is at the TOP end of the prism (template wrapped the other way round). "
                             "That is fine: the map measured where the markers really are.")
        lines.append(f"saved {probe_path}")
        lines.append(f"raw samples: {raw} (poses), {raw_obs} (detections)")
        self.saved_result = result
        return lines


def pose_row(p: Pose) -> list[float]:
    rvec, _ = cv2.Rodrigues(p.R)
    return [*np.round(rvec.ravel(), 6), *np.round(p.t, 4), round(p.rms_px, 3), p.corners]
