"""Points derived from measured ones: a midpoint, a circle's centre (a hole's rim, or
a point turning about a pin: three or more places of it), a sphere's centre (a ball
joint: four or more), a plane's centre and normal (three or more), a point along a
circle's axis (the pin a part turns about), the ends of an axis through two points or
more (a pin's two ends), where two lines cross (or come closest) and a point projected
onto a plane. Each returns the point and what to know about the fit."""

from __future__ import annotations

import numpy as np

# kind -> points needed (a projection: a point and a plane point)
KINDS = {"midpoint": 2, "circle": 3, "sphere": 4, "plane": 3, "circle axis": 3, "axis end": 2,
         "intersection": 4, "projection": 2}
AXIS_LENGTH_MM = 50.0  # how far along a circle's axis its second point is
AXIS_EXTEND_MM = 20.0  # how far past the end points an axis goes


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


def _turn(pts: np.ndarray) -> np.ndarray:
    """The normal the points turn about, in their order (right hand: first, second, third)."""
    return np.cross(pts[1] - pts[0], pts[2] - pts[1])


def plane(pts: np.ndarray) -> tuple[np.ndarray, dict]:
    """The plane through three points (the best fit through more): its centre (the
    points' centroid), the normal (right hand, in the points' order) and how far they
    are off it."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 3:
        raise ValueError("a plane needs three points or more")
    mean = pts.mean(axis=0)
    _, sv, vt = np.linalg.svd(pts - mean)
    if sv[1] < 1e-6 * max(sv[0], 1e-12):
        raise ValueError("the points are in a line: no plane through them")
    n = vt[2] if vt[2] @ _turn(pts) >= 0 else -vt[2]
    rms = float(np.sqrt(np.mean(((pts - mean) @ n) ** 2)))
    return mean, {"text": "plane centre", "normal": [round(float(x), 6) for x in n], "rms_mm": round(rms, 3)}


def circle_axis(pts: np.ndarray, length_mm: float = AXIS_LENGTH_MM) -> tuple[np.ndarray, dict]:
    """A point on the circle's axis, ``length_mm`` from its centre (right hand, in the
    points' order): with the centre, the pin a part turns about."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    centre, info = circle(pts)
    n = np.asarray(info["axis"], float)
    if len(pts) >= 3 and n @ _turn(pts) < 0:
        n = -n
    return centre + n * float(length_mm), {**info, "axis": [round(float(x), 5) for x in n],
                                           "text": f"circle axis, {float(length_mm):g} mm from the centre (r {info['radius_mm']:.2f} mm)"}


def axis_end(pts: np.ndarray, end: int, extend_mm: float = AXIS_EXTEND_MM) -> tuple[np.ndarray, dict]:
    """One end (0: the first point's, 1: the last's) of the axis through the points (two:
    the line through them; more: the best-fit line), ``extend_mm`` past that point."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 2:
        raise ValueError("an axis needs two points or more")
    mean = pts.mean(axis=0)
    _, _, vt = np.linalg.svd(pts - mean)
    u = vt[0] if vt[0] @ (pts[-1] - pts[0]) >= 0 else -vt[0]
    if np.linalg.norm(pts[-1] - pts[0]) < 1e-9:
        raise ValueError("the points are all in one place: no axis")
    t = (pts - mean) @ u
    off = (pts - mean) - np.outer(t, u)
    rms = float(np.sqrt(np.mean((off ** 2).sum(axis=1))))
    at = mean + u * (t[0] - extend_mm if end == 0 else t[-1] + extend_mm)
    return at, {"text": f"axis end, {float(extend_mm):g} mm past {'the first' if end == 0 else 'the last'} point",
                "axis": [round(float(x), 5) for x in u], "length_mm": round(float(t[-1] - t[0]), 3),
                **({"rms_mm": round(rms, 3)} if len(pts) > 2 else {})}


def intersection(pts: np.ndarray) -> tuple[np.ndarray, dict]:
    """Where the line through the first two points and the line through the last two
    cross; in 3D they rarely meet exactly: the middle of where they come closest, and
    how far apart they pass."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) != 4:
        raise ValueError("an intersection needs four points: two for each line")
    p, q = pts[0], pts[2]
    u, v = pts[1] - pts[0], pts[3] - pts[2]
    if np.linalg.norm(u) < 1e-9 or np.linalg.norm(v) < 1e-9:
        raise ValueError("a line's two points are in one place")
    w = p - q
    a, b, c, d, e = u @ u, u @ v, v @ v, u @ w, v @ w
    den = a * c - b * b
    if den < 1e-9 * a * c:
        raise ValueError("the lines are parallel: they don't cross")
    s, t = (b * e - c * d) / den, (a * e - b * d) / den
    c1, c2 = p + s * u, q + t * v
    gap = float(np.linalg.norm(c1 - c2))
    angle = float(np.degrees(np.arccos(min(1.0, abs(b) / np.sqrt(a * c)))))
    return (c1 + c2) / 2, {"text": f"lines cross, {gap:.2f} mm apart there", "gap_mm": round(gap, 3),
                           "angle_deg": round(angle, 2)}


def projection(pt: np.ndarray, centre: np.ndarray, normal) -> tuple[np.ndarray, dict]:
    """The point moved straight onto the plane (centre, normal)."""
    n = np.asarray(normal, float)
    n = n / np.linalg.norm(n)
    d = float((np.asarray(pt, float) - centre) @ n)
    return np.asarray(pt, float) - d * n, {"text": f"projected onto the plane, {d:+.2f} mm off it", "distance_mm": round(d, 3)}


def derive(kind: str, pts: np.ndarray, how: dict | None = None) -> tuple[np.ndarray, dict]:
    """A derived point of this kind from the points; ``how``: its settings (a derived
    point's dict: length_mm, end, extend_mm; a projection's plane normal as "normal")."""
    how = how or {}
    if kind not in KINDS:
        raise ValueError(f"derive: one of {', '.join(KINDS)}")
    if kind == "circle axis":
        return circle_axis(pts, float(how.get("length_mm", AXIS_LENGTH_MM)))
    if kind == "axis end":
        return axis_end(pts, int(how.get("end", 0)), float(how.get("extend_mm", AXIS_EXTEND_MM)))
    if kind == "projection":
        pts = np.asarray(pts, float).reshape(-1, 3)
        if len(pts) != 2 or how.get("normal") is None:
            raise ValueError("a projection needs a point and a plane point")
        return projection(pts[0], pts[1], how["normal"])
    return {"midpoint": midpoint, "circle": circle, "sphere": sphere, "plane": plane,
            "intersection": intersection}[kind](pts)
