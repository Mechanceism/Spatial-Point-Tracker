"""Points derived from measured ones: a midpoint, a circle's centre (a hole's rim, or
a point turning about a pin: three or more places of it), a sphere's centre (a ball
joint: four or more). Each returns the centre and what to know about the fit."""

from __future__ import annotations

import numpy as np

KINDS = {"midpoint": 2, "circle": 3, "sphere": 4}  # kind -> points needed


def midpoint(pts: np.ndarray) -> tuple[np.ndarray, dict]:
    """The middle of two points (the centroid of more)."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 2:
        raise ValueError("a midpoint needs two points or more")
    c = pts.mean(axis=0)
    info = {"text": f"midpoint of {len(pts)}" if len(pts) == 2 else f"centroid of {len(pts)}"}
    if len(pts) == 2:
        info["length_mm"] = round(float(np.linalg.norm(pts[1] - pts[0])), 3)
    return c, info


def circle(pts: np.ndarray) -> tuple[np.ndarray, dict]:
    """The circle through three points (the best fit through more): its centre, radius,
    the axis (the normal of its plane) and how far the points are off it."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 3:
        raise ValueError("a circle needs three points or more")
    mean = pts.mean(axis=0)
    _, sv, vt = np.linalg.svd(pts - mean)
    if sv[1] < 1e-6 * max(sv[0], 1e-12):
        raise ValueError("the points are in a line: no circle through them")
    u, v, n = vt[0], vt[1], vt[2]
    xy = np.column_stack([(pts - mean) @ u, (pts - mean) @ v])
    # x^2 + y^2 = 2 a x + 2 b y + c, least squares (exact for three points)
    A = np.column_stack([2 * xy, np.ones(len(xy))])
    (a, b, c), *_ = np.linalg.lstsq(A, (xy ** 2).sum(axis=1), rcond=None)
    r = float(np.sqrt(c + a * a + b * b))
    centre = mean + a * u + b * v
    radial = np.linalg.norm(xy - [a, b], axis=1) - r
    off_plane = (pts - mean) @ n
    rms = float(np.sqrt(np.mean(radial ** 2 + off_plane ** 2)))
    info = {"text": f"circle centre, r {r:.2f} mm", "radius_mm": round(r, 3), "axis": [round(float(x), 5) for x in n],
            "rms_mm": round(rms, 3)}
    return centre, info


def sphere(pts: np.ndarray) -> tuple[np.ndarray, dict]:
    """The sphere through four points (the best fit through more)."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 4:
        raise ValueError("a sphere needs four points or more")
    A = np.column_stack([2 * pts, np.ones(len(pts))])
    sol, _, rank, _ = np.linalg.lstsq(A, (pts ** 2).sum(axis=1), rcond=None)
    if rank < 4:
        raise ValueError("the points are in a plane: no sphere through them")
    centre, c = sol[:3], sol[3]
    r = float(np.sqrt(c + centre @ centre))
    rms = float(np.sqrt(np.mean((np.linalg.norm(pts - centre, axis=1) - r) ** 2)))
    return centre, {"text": f"sphere centre, r {r:.2f} mm", "radius_mm": round(r, 3), "rms_mm": round(rms, 3)}


def derive(kind: str, pts: np.ndarray) -> tuple[np.ndarray, dict]:
    if kind not in KINDS:
        raise ValueError(f"derive: one of {', '.join(KINDS)}")
    return {"midpoint": midpoint, "circle": circle, "sphere": sphere}[kind](pts)
