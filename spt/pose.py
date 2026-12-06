"""Board pose estimation and rigid transforms."""

from __future__ import annotations

import time
from dataclasses import dataclass

import cv2
import numpy as np

from .calibration import CameraCalibration
from .detect import BoardDetector, Detection

MIN_POSE_CORNERS = 6
MIN_SIGMA_PX = 0.1  # floor for the corner noise used in pose covariances


@dataclass
class Pose:
    """Board-to-camera transform: X_cam = R @ X_board + t (mm)."""

    R: np.ndarray
    t: np.ndarray
    rms_px: float = 0.0
    corners: int = 0
    # First-order uncertainty of (rvec, tvec) from the fit: sigma^2 (J^T J)^-1, 6x6,
    # rad and mm. Only set by estimate_pose (not kept through inverse / compose).
    cov6: np.ndarray | None = None

    @property
    def rvec(self) -> np.ndarray:
        return cv2.Rodrigues(self.R)[0].reshape(3)

    def inverse(self) -> "Pose":
        return Pose(self.R.T, -self.R.T @ self.t, self.rms_px, self.corners)

    def compose(self, other: "Pose") -> "Pose":
        """Apply `other` first, then `self`."""
        return Pose(self.R @ other.R, self.R @ other.t + self.t)

    def apply(self, xyz: np.ndarray) -> np.ndarray:
        return self.R @ np.asarray(xyz, dtype=np.float64) + self.t


def relative_pose(frame: Pose, other: Pose) -> Pose:
    """Pose of `other` expressed in `frame`'s coordinates (both seen by one camera)."""
    return frame.inverse().compose(other)


def estimate_pose(
    detector: BoardDetector,
    det: Detection | None,
    calib: CameraCalibration,
    min_corners: int = MIN_POSE_CORNERS,
) -> Pose | None:
    if det is None or len(det) < min_corners:
        return None
    obj, img = detector.match(det)
    K, dist = calib.camera_matrix, calib.dist_coeffs
    # IPPE is the robust solver for planar targets; LM then polishes the result. A board
    # bent on a curved screen: IPPE on it as if flat, LM on where its corners really are.
    bent = bool(getattr(detector.spec, "bend_mm", 0.0))
    start = detector.match(det, flat=True)[0] if bent else obj
    ok, rvec, tvec = cv2.solvePnP(start, img, K, dist, flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        return None
    rvec, tvec = cv2.solvePnPRefineLM(obj, img, K, dist, rvec, tvec)
    projected, jac = cv2.projectPoints(obj, rvec, tvec, K, dist)
    rms = float(np.sqrt(np.mean(np.sum((projected.reshape(-1, 2) - img) ** 2, axis=1))))
    R, _ = cv2.Rodrigues(rvec)
    if not (np.isfinite(rms) and np.all(np.isfinite(R)) and np.all(np.isfinite(tvec))):
        return None  # a degenerate fit (e.g. corners nearly in a line)
    return Pose(R, tvec.reshape(3).astype(np.float64), rms, len(obj), _pose_covariance(jac[:, :6], rms, len(obj)))


def mean_pose(poses: list[Pose]) -> Pose:
    """The average of poses close together: mean translation, and the rotation nearest
    the mean rotation matrix."""
    U, _, Vt = np.linalg.svd(np.mean([p.R for p in poses], axis=0))
    d = np.sign(np.linalg.det(U @ Vt))
    R = U @ np.diag([1.0, 1.0, d]) @ Vt
    return Pose(R, np.mean([p.t for p in poses], axis=0), float(np.mean([p.rms_px for p in poses])),
                poses[-1].corners)


def interpolate_pose(a: Pose, b: Pose, f: float) -> Pose:
    """The pose a fraction ``f`` of the way from ``a`` to ``b``: translation along the
    line, rotation along the shortest turn between them."""
    rv, _ = cv2.Rodrigues(a.R.T @ b.R)
    dR, _ = cv2.Rodrigues(rv * f)
    return Pose(a.R @ dR, a.t + f * (b.t - a.t), max(a.rms_px, b.rms_px), min(a.corners, b.corners))


def turn_deg(a: Pose, b: Pose) -> float:
    """The angle between two poses' rotations (degrees)."""
    return float(np.degrees(np.arccos(np.clip((np.trace(a.R.T @ b.R) - 1) / 2, -1.0, 1.0))))


class PoseSmoother:
    """Steadies a pose for display: the average of the last ``n`` frames, started again
    when the pose jumps (the camera or the object really moved). Missed for up to
    ``hold_s`` seconds (a flicker), it is held where it was last seen (``held`` is True)."""

    def __init__(self, n: int = 8, jump_mm: float = 15.0, jump_deg: float = 5.0, hold_s: float = 0.0):
        self.n, self.jump_mm, self.jump_deg, self.hold_s = max(1, int(n)), jump_mm, jump_deg, hold_s
        self.poses: list[Pose] = []
        self.seen_at: float | None = None
        self.held = False

    def update(self, pose: Pose | None, now: float | None = None) -> Pose | None:
        now = time.perf_counter() if now is None else now
        if pose is None:
            if self.poses and self.seen_at is not None and now - self.seen_at <= self.hold_s:
                self.held = True
                return mean_pose(self.poses)
            self.poses.clear()
            self.held = False
            return None
        self.seen_at, self.held = now, False
        if self.poses:
            last = self.poses[-1]
            if np.linalg.norm(pose.t - last.t) > self.jump_mm or turn_deg(last, pose) > self.jump_deg:
                self.poses.clear()
        self.poses = (self.poses + [pose])[-self.n:]
        return mean_pose(self.poses)


def _pose_covariance(J: np.ndarray, rms: float, n: int) -> np.ndarray | None:
    """sigma^2 (J^T J)^-1 for the 6 pose parameters, sigma from the residuals.

    `rms` is the RMS of the 2D residual lengths, i.e. of both coordinates together, so
    the per-coordinate noise is rms / sqrt(2) (corrected for the 6 fitted parameters)."""
    dof = max(2 * n - 6, 1)
    sigma = max(rms / np.sqrt(2) * np.sqrt(2 * n / dof), MIN_SIGMA_PX)
    try:
        return sigma ** 2 * np.linalg.inv(J.T @ J)
    except np.linalg.LinAlgError:
        return None


def pose_row(p: Pose) -> list[float]:
    """A pose as CSV columns: rotation vector, translation (mm), fit RMS (px), corners."""
    rvec, _ = cv2.Rodrigues(p.R)
    return [*np.round(rvec.ravel(), 6), *np.round(p.t, 4), round(p.rms_px, 3), p.corners]
