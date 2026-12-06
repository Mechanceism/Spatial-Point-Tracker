"""Derive tools: axes, planes, projections, intersections; points made without
keeping the points used."""

import numpy as np
import pytest
from test_project import cap

from spt import fits
from spt.project import Project


def test_fits_plane_axis_intersection_projection():
    pts = np.array([[0, 0, 5], [100, 0, 5], [100, 60, 5], [0, 60, 5.0]])
    c, info = fits.plane(pts)
    assert c == pytest.approx([50, 30, 5]) and info["normal"] == pytest.approx([0, 0, 1]) and info["rms_mm"] == 0
    assert fits.plane(pts[::-1])[1]["normal"] == pytest.approx([0, 0, -1])  # right hand, in the points' order
    with pytest.raises(ValueError, match="in a line"):
        fits.plane(np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0.0]]))
    q, info = fits.projection(np.array([20, 10, 12.5]), c, info["normal"])
    assert q == pytest.approx([20, 10, 5]) and info["distance_mm"] == pytest.approx(7.5)
    # A part turning about a pin along z: its axis, 50 mm from the centre.
    ring = np.array([[10 + 30 * np.cos(a), 20 + 30 * np.sin(a), 7] for a in np.radians([0, 80, 170])])
    end, info = fits.circle_axis(ring)
    assert end == pytest.approx([10, 20, 57]) and info["radius_mm"] == pytest.approx(30)
    # A pin's two ends: the axis goes 20 mm past each.
    a, _ = fits.axis_end(np.array([[0, 0, 0], [0, 0, 40.0]]), 0)
    b, info = fits.axis_end(np.array([[0, 0, 0], [0, 0, 40.0]]), 1)
    assert a == pytest.approx([0, 0, -20]) and b == pytest.approx([0, 0, 60]) and info["length_mm"] == pytest.approx(40)
    # Two lines that pass 2 mm apart: the middle of where they come closest.
    x, info = fits.intersection(np.array([[-10, 0, 0], [10, 0, 0], [5, -10, 2], [5, 10, 2.0]]))
    assert x == pytest.approx([5, 0, 1]) and info["gap_mm"] == pytest.approx(2) and info["angle_deg"] == pytest.approx(90)
    with pytest.raises(ValueError, match="parallel"):
        fits.intersection(np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0.0]]))


def make(tmp_path, pts):
    p = Project.create("tools", tmp_path)
    for name, xyz in pts.items():
        p.add_point(name)
        p.record(name, cap(xyz))
    return p


def rows(p):
    return {r["name"]: r for r in p.table()}


def test_axis_tools_make_line_groups(tmp_path):
    ring = {f"r{i}": [10 + 30 * np.cos(a), 20 + 30 * np.sin(a), 7] for i, a in enumerate(np.radians([0, 80, 170]))}
    p = make(tmp_path, {"top": [0, 0, 40], "bottom": [0, 0, 0], **ring})
    assert p.derive("axis", ["bottom", "top"]) == ["axis 1 a", "axis 1 mid", "axis 1 b"]
    r = rows(p)
    assert r["axis 1 a"]["xyz"] == pytest.approx([0, 0, -20]) and r["axis 1 b"]["xyz"] == pytest.approx([0, 0, 60])
    assert {q.name for q in p.points if q.group == "axis 1"} == {"axis 1 a", "axis 1 mid", "axis 1 b"}
    assert p.line_info()["axis 1"]["line"] == "direct" and p.line_info()["axis 1"]["length_mm"] == pytest.approx(80)
    assert p.derive("circle axis", list(ring)) == ["axis 2 centre", "axis 2 end"]
    r = rows(p)
    assert r["axis 2 centre"]["xyz"] == pytest.approx([10, 20, 7]) and r["axis 2 end"]["xyz"] == pytest.approx([10, 20, 57])
    p.record("top", cap([0, 0, 50]))  # they follow their points
    assert rows(p)["axis 1 b"]["xyz"] == pytest.approx([0, 0, 70])
    p.undo(); p.undo(); p.undo()  # the capture, the circle axis, the axis
    assert "axis 1" not in p.groups and not any(q.group for q in p.points)


def test_plane_projection_and_intersection(tmp_path):
    p = make(tmp_path, {"a": [0, 0, 5], "b": [100, 0, 5], "c": [100, 60, 5], "lift": [20, 10, 12.5],
                        "l1": [-10, 0, 0], "l2": [10, 0, 0], "m1": [5, -10, 2], "m2": [5, 10, 2]})
    assert p.derive("plane", ["a", "b", "c"]) == ["plane 1"]
    assert rows(p)["plane 1"]["xyz"] == pytest.approx([200 / 3, 20, 5], abs=1e-3)
    with pytest.raises(ValueError, match="one plane point"):
        p.derive("projection", ["lift", "a"])
    assert p.derive("projection", ["lift", "plane 1"]) == ["lift on plane 1"]
    r = rows(p)["lift on plane 1"]
    assert r["xyz"] == pytest.approx([20, 10, 5]) and "+7.50 mm off" in r["confidence"]["detail"]
    with pytest.raises(ValueError, match="four points"):
        p.derive("intersection", ["l1", "l2", "m1"])
    assert p.derive("intersection", ["l1", "l2", "m1", "m2"]) == ["cross 1"]
    assert rows(p)["cross 1"]["xyz"] == pytest.approx([5, 0, 1])
    p.record("c", cap([100, 60, 25]))  # the plane tilts: the projection follows
    assert rows(p)["lift on plane 1"]["xyz"][2] != pytest.approx(5)


def test_derived_points_without_keeping_the_points_used(tmp_path):
    ring = {f"r{i}": [50 + 20 * np.cos(a), 10 + 20 * np.sin(a), 5.0] for i, a in enumerate(np.radians([0, 100, 200]))}
    p = make(tmp_path, {**ring, "x": [1, 2, 3], "y": [5, 2, 3]})
    p.derive("midpoint", ["x", "y"])
    with pytest.raises(ValueError, match="mid 1 is made from x, y: keep the points used"):
        p.derive("midpoint", ["x", "y"], keep=False)
    assert p.derive("circle", list(ring), keep=False) == ["circle 1"]
    assert [q.name for q in p.points] == ["circle 1", "x", "y", "mid 1"]  # the ring is gone
    r = rows(p)["circle 1"]
    assert r["xyz"] == pytest.approx([50, 10, 5], abs=1e-3) and r["confidence"]["level"] == "derived"
    assert "not kept" in r["confidence"]["detail"] and "stays where it was made" in r["confidence"]["detail"]
    q = Project.load(p.folder)  # kept with the project: where it is, the fit, where its points were
    assert q.point("circle 1").xyz == pytest.approx([50, 10, 5], abs=1e-3)
    assert set(q.point("circle 1").derived["used"]) == set(ring)
    # It can be moved like a measured point.
    assert p.move_points(["circle 1"], (0, 0, 10)) == ["circle 1"]
    assert rows(p)["circle 1"]["xyz"] == pytest.approx([50, 10, 15], abs=1e-3)
    p.undo(); p.undo()
    assert set(ring) <= {q.name for q in p.points} and "circle 1" not in {q.name for q in p.points}
    # The 3-point frame's points can't go.
    p.set_frame("r0", "r1", "r2")
    with pytest.raises(ValueError, match="3-point frame"):
        p.derive("circle", list(ring), keep=False)


def test_a_flat_plane_can_have_a_box_set_by_points(tmp_path):
    p = make(tmp_path, {"a": [0, 0, 5], "b": [100, 0, 5], "c": [100, 60, 5], "d": [0, 60, 5],
                        "far": [150, 30, 9], "k1": [10, 10, 0], "k2": [40, 30, 0], "k3": [10, 30, 0], "k4": [40, 10, 0], "e": [50, 0, 20]})
    p.derive("plane", ["a", "b", "c", "d"])
    assert "box" not in rows(p)["plane 1"]["confidence"]["detail"] and p.overlay_lines() == []
    p.set_plane_box("plane 1", ["a", "b", "c", "d"])  # its own points
    r = rows(p)["plane 1"]
    assert r["derived"]["box_mm"] == pytest.approx([100, 60]) or r["derived"]["box_mm"] == pytest.approx([60, 100])
    assert "box 100.0 x 60.0 mm" in r["confidence"]["detail"] or "box 60.0 x 100.0 mm" in r["confidence"]["detail"]
    (name, outline), = p.overlay_lines()  # drawn as a closed outline
    assert name == "plane 1" and len(outline) == 5 and np.allclose(outline[0], outline[-1])
    # A projection onto it is held inside the box.
    p.derive("projection", ["far", "plane 1"])
    r = rows(p)["far on plane 1"]
    assert r["xyz"] == pytest.approx([100, 30, 5], abs=1e-3) and "held at its edge, 50.00 mm over" in r["confidence"]["detail"]
    # A box from other points (moved onto the plane); it follows them.
    p.set_plane_box("plane 1", ["k1", "k2", "k3", "k4"])
    assert sorted(rows(p)["plane 1"]["derived"]["box_mm"]) == pytest.approx([20, 30])
    p.record("k2", cap([70, 30, 0]))
    p.record("k4", cap([70, 10, 0]))
    assert sorted(rows(p)["plane 1"]["derived"]["box_mm"]) == pytest.approx([20, 60])
    p.remove_point("k2")  # a box point gone: the plane stays, without its box
    r = rows(p)["plane 1"]
    assert r["xyz"] is not None and "no box: k2 is gone" in r["confidence"]["detail"]
    p.undo()
    assert sorted(rows(p)["plane 1"]["derived"]["box_mm"]) == pytest.approx([20, 60])
    p.set_plane_box("plane 1", [])
    assert "box_mm" not in rows(p)["plane 1"]["derived"]
    with pytest.raises(ValueError, match="three points or more"):
        p.set_plane_box("plane 1", ["a", "b"])
    with pytest.raises(ValueError, match="in a line"):
        p.set_plane_box("plane 1", ["a", "b", "e"])  # e lands between a and b on the plane
    assert "bounds" not in p.point("plane 1").derived  # refused: as it was
    with pytest.raises(ValueError, match="isn't a plane"):
        p.set_plane_box("a", ["a", "b", "c"])


def test_a_plane_made_without_its_points_gets_its_box_from_where_they_were(tmp_path):
    p = make(tmp_path, {"a": [0, 0, 5], "b": [100, 0, 5], "c": [100, 60, 5], "d": [0, 60, 5]})
    p.derive("plane", ["a", "b", "c", "d"], keep=False)
    p.set_plane_box("plane 1", ["a", "b", "c", "d"])  # gone from the list, kept inside the plane
    assert sorted(rows(p)["plane 1"]["derived"]["box_mm"]) == pytest.approx([60, 100])
    # Moved (turned 90 degrees about z, shifted up): the box and normal go with it.
    p.move_points(["plane 1"], (0, 0, 10), "z", 90)
    info = p.point("plane 1").derived["info"]
    xs = sorted(c[0] for c in info["corners"])
    assert xs[-1] - xs[0] == pytest.approx(60, abs=1e-3) and all(c[2] == pytest.approx(15) for c in info["corners"])
    assert np.abs(info["normal"]) == pytest.approx([0, 0, 1], abs=1e-6)
