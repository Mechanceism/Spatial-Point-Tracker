"""Lines: a group whose points are joined one by one, in the list's order.

- **direct**: straight from point to point;
- **spline**: a smooth curve through every point (a cubic Hermite spline). Each point's
  tangent is the direction from the point before it to the one after it (half that
  chord: a Catmull-Rom spline), times the point's **tangent size**: 1 the usual curve,
  0 a sharp corner there, more than 1 rounder and fuller. At the ends the tangent points
  at the neighbour.
"""

from __future__ import annotations

import numpy as np

KINDS = ("direct", "spline")
SAMPLES = 24  # points drawn per spline segment
TANGENT_MAX = 5.0


def tangents(pts: np.ndarray, sizes=None) -> np.ndarray:
    """Each point's tangent (mm per segment) for the spline, scaled by its size."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    n = len(pts)
    m = np.zeros_like(pts)
    if n < 2:
        return m
    m[0] = pts[1] - pts[0]
    m[-1] = pts[-1] - pts[-2]
    if n > 2:
        m[1:-1] = (pts[2:] - pts[:-2]) / 2
    sizes = np.ones(n) if sizes is None else np.asarray(sizes, float).reshape(n)
    return m * sizes[:, None]


def curve(kind: str, pts: np.ndarray, sizes=None, samples: int = SAMPLES) -> np.ndarray:
    """The line through the points as a polyline (N x 3, mm): the points themselves when
    direct, ``samples`` steps per segment when a spline."""
    if kind not in KINDS:
        raise ValueError(f"a line is one of {', '.join(KINDS)}")
    pts = np.asarray(pts, float).reshape(-1, 3)
    if kind == "direct" or len(pts) < 2:
        return pts.copy()
    m = tangents(pts, sizes)
    s = np.linspace(0, 1, samples + 1)[:-1, None]
    h00, h10 = 2 * s ** 3 - 3 * s ** 2 + 1, s ** 3 - 2 * s ** 2 + s
    h01, h11 = -2 * s ** 3 + 3 * s ** 2, s ** 3 - s ** 2
    out = [h00 * pts[i] + h10 * m[i] + h01 * pts[i + 1] + h11 * m[i + 1] for i in range(len(pts) - 1)]
    return np.vstack(out + [pts[-1:]])


def length(poly: np.ndarray) -> float:
    poly = np.asarray(poly, float).reshape(-1, 3)
    return float(np.linalg.norm(np.diff(poly, axis=0), axis=1).sum()) if len(poly) > 1 else 0.0
