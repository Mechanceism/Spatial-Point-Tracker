"""Synthetic photos of boards seen by a known pinhole camera (no distortion)."""

from __future__ import annotations

import cv2
import numpy as np

from spt.boards import BoardSpec, render_raster

SIZE = (1600, 1200)
K = np.array([[1400.0, 0.0, 803.0], [0.0, 1400.0, 597.0], [0.0, 0.0, 1.0]])


def rot(rx_deg: float = 0.0, ry_deg: float = 0.0, rz_deg: float = 0.0) -> np.ndarray:
    R, _ = cv2.Rodrigues(np.array([np.radians(rx_deg), 0.0, 0.0]))
    Ry, _ = cv2.Rodrigues(np.array([0.0, np.radians(ry_deg), 0.0]))
    Rz, _ = cv2.Rodrigues(np.array([0.0, 0.0, np.radians(rz_deg)]))
    return R @ Ry @ Rz


def look_at(target: np.ndarray, rx_deg: float, ry_deg: float, distance: float) -> tuple[np.ndarray, np.ndarray]:
    """Camera pose (world->camera R, t) viewing `target` (world frame = board frame,
    z into the board) from `distance` mm, tilted by rx/ry degrees."""
    R = rot(rx_deg, ry_deg)
    t = np.array([0.0, 0.0, distance]) - R @ target
    return R, t


def render(boards: list[tuple[BoardSpec, np.ndarray, np.ndarray]], K: np.ndarray = K,
           size: tuple[int, int] = SIZE, px_per_mm: float = 8.0, supersample: int = 2) -> np.ndarray:
    """Render each (spec, R, t) board (board->camera pose) into one grayscale photo."""
    w, h = size
    ss = supersample
    # Pixel centre u in the supersampled image is (u + 0.5) / ss - 0.5 in the final one.
    S_img = np.array([[ss, 0, (ss - 1) / 2], [0, ss, (ss - 1) / 2], [0, 0, 1.0]])
    canvas = np.full((h * ss, w * ss), 255, dtype=np.uint8)
    for spec, R, t in boards:
        src = render_raster(spec, px_per_mm)
        # Source pixel centre (u, v) is board point ((u + 0.5) / ppm, (v + 0.5) / ppm).
        S_src = np.array([[1 / px_per_mm, 0, 0.5 / px_per_mm], [0, 1 / px_per_mm, 0.5 / px_per_mm], [0, 0, 1.0]])
        H = S_img @ K @ np.column_stack([R[:, 0], R[:, 1], t]) @ S_src
        warped = cv2.warpPerspective(src, H, (w * ss, h * ss), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=255)
        mask = cv2.warpPerspective(np.full_like(src, 255), H, (w * ss, h * ss), flags=cv2.INTER_NEAREST,
                                   borderMode=cv2.BORDER_CONSTANT, borderValue=0) > 0
        canvas[mask] = warped[mask]
    return cv2.resize(canvas, (w, h), interpolation=cv2.INTER_AREA)


def render_screen(scene, R: np.ndarray, t: np.ndarray, K: np.ndarray = K, size: tuple[int, int] = SIZE,
                  supersample: int = 2) -> np.ndarray:
    """A photo of a scene on its screen, flat or curved (scene.curve_mm), with the
    camera at (R, t): X_cam = R X_screen + t in the scene's screen frame (x from the
    centre column, y down from the top, z into the screen)."""
    w, h = size
    ss = supersample
    img = scene.image()
    us, vs = np.meshgrid((np.arange(w * ss) + 0.5) / ss - 0.5, (np.arange(h * ss) + 0.5) / ss - 0.5)
    rays = np.linalg.inv(K) @ np.stack([us.ravel(), vs.ravel(), np.ones(us.size)])
    d = R.T @ rays  # directions in the screen frame
    c = -R.T @ t  # the camera's centre
    p, r = scene.pitch_mm, scene.curve_mm
    if r:  # the cylinder x^2 + (z + r)^2 = r^2 (axis in front of the screen); the camera is inside it
        a = d[0] ** 2 + d[2] ** 2
        b = 2 * (c[0] * d[0] + (c[2] + r) * d[2])
        cc = c[0] ** 2 + (c[2] + r) ** 2 - r ** 2
        lam = (-b + np.sqrt(np.maximum(b * b - 4 * a * cc, 0))) / (2 * a)
        x, y, z = c[:, None] + lam * d
        s = r * np.arctan2(x, z + r)
    else:
        lam = -c[2] / d[2]
        x, y, _ = c[:, None] + lam * d
        s = x
    map_u = (s / p + scene.width_px / 2.0 - 0.5).reshape(us.shape).astype(np.float32)
    map_v = (y / p - 0.5).reshape(us.shape).astype(np.float32)
    out = cv2.remap(img, map_u, map_v, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    return cv2.resize(out, (w, h), interpolation=cv2.INTER_AREA)
