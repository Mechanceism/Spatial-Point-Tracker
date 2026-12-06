"""Points derived from measured ones: a midpoint, a circle's centre (a hole's rim, or
a point turning about a pin: three or more places of it), a sphere's centre (a ball
joint: four or more), a plane's centre and normal (three or more), a point along a
circle's axis (the pin a part turns about), the ends of an axis through two points or
more (a pin's two ends), where two lines cross (or come closest) and a point projected
onto a plane. Each returns the point and what to know about the fit."""

from __future__ import annotations

import cv2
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


def plane_box(centre: np.ndarray, normal, pts: np.ndarray) -> tuple[np.ndarray, tuple[float, float]]:
    """A flat plane's bounding box: the smallest rectangle in the plane around these
    points (each moved straight onto the plane). Its 4 corners, in order, and its size."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 3:
        raise ValueError("a box needs three points or more (not in a line)")
    n = np.asarray(normal, float)
    n = n / np.linalg.norm(n)
    e = np.eye(3)[int(np.argmin(np.abs(n)))]
    u = np.cross(n, e)
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    xy = np.column_stack([(pts - centre) @ u, (pts - centre) @ v]).astype(np.float32)
    rect = cv2.minAreaRect(xy)
    w, h = (float(x) for x in rect[1])
    if min(w, h) < 1e-3:
        raise ValueError("the box's points are in a line on the plane: no box")
    corners = np.array([np.asarray(centre, float) + u * a + v * b for a, b in cv2.boxPoints(rect).astype(float)])
    return corners, (w, h)


def plane(pts: np.ndarray, bound_pts: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """The plane through three points (the best fit through more): its centre (the
    points' centroid), the normal (right hand, in the points' order) and how far they
    are off it; with ``bound_pts``, its box (plane_box: "corners", "box_mm")."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    if len(pts) < 3:
        raise ValueError("a plane needs three points or more")
    mean = pts.mean(axis=0)
    _, sv, vt = np.linalg.svd(pts - mean)
    if sv[1] < 1e-6 * max(sv[0], 1e-12):
        raise ValueError("the points are in a line: no plane through them")
    n = vt[2] if vt[2] @ _turn(pts) >= 0 else -vt[2]
    rms = float(np.sqrt(np.mean(((pts - mean) @ n) ** 2)))
    info = {"text": "plane centre", "normal": [round(float(x), 6) for x in n], "rms_mm": round(rms, 3)}
    if bound_pts is not None:
        info.update(box_info(mean, n, bound_pts))
    return mean, info


def box_info(centre: np.ndarray, normal, bound_pts: np.ndarray) -> dict:
    """A plane's box for its info: corners, size, and the text."""
    corners, (w, h) = plane_box(centre, normal, bound_pts)
    return {"corners": [[round(float(x), 4) for x in c] for c in corners], "box_mm": [round(w, 3), round(h, 3)]}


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


def projection(pt: np.ndarray, centre: np.ndarray, normal, corners=None) -> tuple[np.ndarray, dict]:
    """The point moved straight onto the plane (centre, normal); a plane with a box
    (``corners``): held inside it (moved to its nearest edge when it falls outside)."""
    n = np.asarray(normal, float)
    n = n / np.linalg.norm(n)
    d = float((np.asarray(pt, float) - centre) @ n)
    q = np.asarray(pt, float) - d * n
    info = {"text": f"projected onto the plane, {d:+.2f} mm off it", "distance_mm": round(d, 3)}
    if corners is not None:
        c = np.asarray(corners, float)
        e1, e2 = c[1] - c[0], c[3] - c[0]
        s, t = (q - c[0]) @ e1 / (e1 @ e1), (q - c[0]) @ e2 / (e2 @ e2)
        if not (0 <= s <= 1 and 0 <= t <= 1):
            held = c[0] + min(max(s, 0.0), 1.0) * e1 + min(max(t, 0.0), 1.0) * e2
            info.update(text=info["text"] + f"; outside the plane's box: held at its edge, {np.linalg.norm(held - q):.2f} mm over",
                        held_mm=round(float(np.linalg.norm(held - q)), 3))
            q = held
    return q, info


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
        return projection(pts[0], pts[1], how["normal"], how.get("corners"))
    if kind == "plane":
        return plane(pts, how.get("bound_pts"))
    return {"midpoint": midpoint, "circle": circle, "sphere": sphere, "intersection": intersection}[kind](pts)
