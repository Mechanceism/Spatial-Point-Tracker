"""Pivot calibration: find the probe tip by rotating the probe around it.

With the tip held in a small dent, every probe pose (R_i, t_i) satisfies
    R_i @ tip + t_i = P
where `tip` is the tip in the probe frame and P is the fixed dent position in the
camera frame. Stacking [R_i  -I] [tip; P] = -t_i over all poses gives a linear least
squares problem. The residual (how far each pose puts the tip from P) shows how good
the calibration is; it needs rotations in several directions to be well determined.

Twisting the probe about the line through the tip (for a prism probe: its own axis)
fixes the tip's position across that line but says nothing about its distance along
it; only *tilting* that line does. So the spread that counts is the tilt: how far the
direction from the tip to the probe origin swings (:func:`tilt_spread`).

Several cameras can watch the same pivot: each has its own pivot point (in its own
frame) and they share the tip, so no camera needs to know where the others are.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .pose import Pose


@dataclass
class PivotResult:
    tip: np.ndarray  # probe frame, mm
    pivot: np.ndarray  # first camera's frame (or whatever frame the poses are in), mm
    residuals: np.ndarray  # per pose, mm
    rms_mm: float
    spread_deg: float  # how widely the probe was rotated (largest angle from the mean orientation)
    tilt_deg: float  # how widely the tip-to-probe line was tilted (twist about it excluded)
    condition: float  # condition number of the system (large = poorly determined)
    pivots: dict[int, np.ndarray] = field(default_factory=dict)  # camera -> pivot in that camera's frame
    groups: np.ndarray | None = None  # camera of each pose

    @property
    def samples(self) -> int:
        return len(self.residuals)

    def camera_rms(self) -> dict[int, float]:
        """Residual RMS per camera."""
        g = self.groups if self.groups is not None else np.zeros(len(self.residuals), int)
        return {int(c): float(np.sqrt(np.mean(self.residuals[g == c] ** 2))) for c in np.unique(g)}

    def offset(self, pose: Pose, camera: int = 0) -> float:
        """How far this pose puts the tip from its camera's pivot (mm): a tip that
        lifted or slipped out of the dent shows up here."""
        return float(np.linalg.norm(pose.R @ self.tip + pose.t - self.pivots.get(camera, self.pivot)))


def solve_pivot(poses: list[Pose], groups: list[int] | None = None) -> PivotResult:
    """Least squares tip (shared) and pivot (one per camera).

    ``groups`` gives the camera of each pose. Every camera has its own frame, so each
    gets its own pivot point; the tip, in the probe frame, is common to all. No camera
    needs to know where the others are, and their weak directions (depth) differ, so
    the shared tip is pinned down better than by any one camera.
    """
    if len(poses) < 3:
        raise ValueError("need at least 3 poses")
    g = np.zeros(len(poses), int) if groups is None else np.asarray(groups, int)
    cams = [int(c) for c in np.unique(g)]
    col = {c: 3 + 3 * i for i, c in enumerate(cams)}
    A = np.zeros((3 * len(poses), 3 + 3 * len(cams)))
    b = np.zeros(3 * len(poses))
    for i, p in enumerate(poses):
        A[3 * i:3 * i + 3, :3] = p.R
        A[3 * i:3 * i + 3, col[g[i]]:col[g[i]] + 3] = -np.eye(3)
        b[3 * i:3 * i + 3] = -p.t
    x, *_ = np.linalg.lstsq(A, b, rcond=None)
    tip = x[:3]
    pivots = {c: x[col[c]:col[c] + 3] for c in cams}
    residuals = np.array([np.linalg.norm(p.R @ tip + p.t - pivots[g[i]]) for i, p in enumerate(poses)])
    by_cam = [[p for p, c in zip(poses, g) if c == cam] for cam in cams]
    return PivotResult(
        tip=tip,
        pivot=pivots[cams[0]],
        residuals=residuals,
        rms_mm=float(np.sqrt(np.mean(residuals**2))),
        spread_deg=max(rotation_spread(ps) for ps in by_cam),
        tilt_deg=max(tilt_spread(ps, tip) for ps in by_cam),
        condition=float(np.linalg.cond(A)),
        pivots=pivots,
        groups=g,
    )


def solve_pivot_robust(poses: list[Pose], reject_factor: float = 3.0, min_keep: float = 0.7,
                       groups: list[int] | None = None) -> tuple[PivotResult, list[int]]:
    """Solve, drop poses whose residual is far above the rest (tip slipped, bad
    detection), and solve again. Returns the result and the indices kept."""
    g = None if groups is None else list(groups)
    keep = list(range(len(poses)))

    def solve(idx):
        return solve_pivot([poses[i] for i in idx], None if g is None else [g[i] for i in idx])

    result = solve(keep)
    for _ in range(3):
        median = float(np.median(result.residuals))
        limit = max(reject_factor * median, 0.3)
        new_keep = [keep[i] for i, r in enumerate(result.residuals) if r <= limit]
        if len(new_keep) == len(keep) or len(new_keep) < max(6, min_keep * len(poses)):
            break
        keep = new_keep
        result = solve(keep)
    return result, keep


def rotation_spread(poses: list[Pose]) -> float:
    """Largest rotation angle (degrees) between any pose and the mean orientation."""
    if not poses:
        return 0.0
    # Average orientation via the SVD of the summed rotation matrices.
    U, _, Vt = np.linalg.svd(sum(p.R for p in poses))
    mean = U @ Vt
    angles = [np.degrees(np.arccos(np.clip((np.trace(mean.T @ p.R) - 1) / 2, -1.0, 1.0))) for p in poses]
    return float(max(angles))


def tilt_spread(poses: list[Pose], tip: np.ndarray) -> float:
    """Largest angle (degrees) between the tip-to-probe-origin direction of any pose
    and the mean direction. Twist about that line does not count. With the tip at the
    probe origin there is no line: falls back to :func:`rotation_spread`."""
    tip = np.asarray(tip, float)
    if not poses:
        return 0.0
    if np.linalg.norm(tip) < 1.0:
        return rotation_spread(poses)
    u = np.array([p.R @ (-tip) for p in poses])
    u /= np.linalg.norm(u, axis=1, keepdims=True)
    mean = u.mean(0)
    mean /= np.linalg.norm(mean)
    return float(np.degrees(np.arccos(np.clip(u @ mean, -1.0, 1.0))).max())
