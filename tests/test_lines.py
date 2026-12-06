"""Line groups: points joined in the list's order, straight or as a spline."""

import numpy as np
import pytest
from test_digitize import K, SIZE
from test_project import cap

from spt import lines
from spt.calibration import CameraCalibration
from spt.project import Project


def test_direct_line_is_the_points_and_a_spline_goes_through_them():
    pts = np.array([[0, 0, 0], [100, 0, 0], [100, 50, 0], [0, 80, 10]], float)
    assert np.array_equal(lines.curve("direct", pts), pts)
    sp = lines.curve("spline", pts)
    assert len(sp) == 3 * lines.SAMPLES + 1
    assert np.allclose(sp[:: lines.SAMPLES], pts)  # through every point, in order
    direct = lines.length(pts)
    assert direct == pytest.approx(100 + 50 + np.hypot(100, np.hypot(30, 10)))
    # Tangent size 0 everywhere: straight from point to point (corners at each one).
    assert lines.length(lines.curve("spline", pts, [0, 0, 0, 0])) == pytest.approx(direct)
    assert lines.length(sp) > direct  # rounded: longer than the chords
    # Bigger tangents: fuller, longer.
    assert lines.length(lines.curve("spline", pts, [2, 2, 2, 2])) > lines.length(sp)
    with pytest.raises(ValueError, match="direct, spline"):
        lines.curve("arc", pts)


def test_spline_through_points_on_an_arc_is_close_to_the_arc():
    a = np.radians(np.arange(0, 91, 15))
    pts = np.column_stack([100 * np.cos(a), 100 * np.sin(a), np.zeros_like(a)])
    sp = lines.curve("spline", pts)
    assert lines.length(sp) == pytest.approx(100 * np.pi / 2, rel=0.005)
    assert np.abs(np.linalg.norm(sp[:, :2], axis=1) - 100).max() < 0.6  # mm off the arc


def test_line_groups_in_a_project(tmp_path):
    p = Project.create("lines", root=tmp_path)
    for name, xyz in (("a", (0, 0, 0)), ("b", (100, 0, 0)), ("c", (100, 50, 0))):
        p.add_point(name)
        p.record(name, cap(xyz))
    p.add_point("d")  # not captured: left out of the line
    p.set_group(["a", "b", "c", "d"], "edge")
    with pytest.raises(ValueError, match="no group"):
        p.set_line("nope", "direct")
    p.set_line("edge", "direct")
    info = p.line_info()["edge"]
    assert info["line"] == "direct" and info["length_mm"] == pytest.approx(150) and info["missing"] == ["d"]
    (g, poly), = p.overlay_lines()
    assert g == "edge" and np.allclose(poly, [[0, 0, 0], [100, 0, 0], [100, 50, 0]])
    # The list's order is the line's order.
    p.nudge(["c"], step=-1)
    assert p.line_info()["edge"]["length_mm"] == pytest.approx(np.hypot(100, 50) + 50, abs=1e-3)
    p.undo()
    # A spline, with a corner at b (tangent 0).
    with pytest.raises(ValueError, match="isn't a spline"):
        p.set_tangent("edge", "b", 0)
    p.set_line("edge", "spline")
    curved = p.line_info()["edge"]["length_mm"]
    assert curved > 150
    p.set_tangent("edge", "b", 0)
    assert p.line_info()["edge"]["length_mm"] == pytest.approx(150, abs=1e-3)  # ends aim along the chords: straight
    with pytest.raises(ValueError, match="0 to 5"):
        p.set_tangent("edge", "b", -1)
    # Kept with the project, through renames; where grabbed points would go is drawn too.
    p.rename_point("b", "corner")
    p.rename_group("edge", "rim")
    q = Project.load(p.folder)
    assert q.groups == {"rim": {"line": "spline", "tangents": {"corner": 0.0}}}
    (_, moved), = q.overlay_lines({"c": np.array([100.0, 80.0, 0.0])})
    assert np.allclose(moved[-1], [100, 80, 0])
    # Out of the group: its tangent goes; the group gone: so is its line.
    p.set_group(["corner"], "")
    assert p.groups["rim"]["tangents"] == {}
    p.undo()
    assert p.groups["rim"]["tangents"] == {"corner": 0.0}
    p.set_group(["a", "corner", "c", "d"], "")
    assert p.groups == {} and p.overlay_lines() == []
    p.undo()
    p.set_line("rim", None)
    assert "rim" not in p.line_info()
    p.undo()
    assert p.line_info()["rim"]["line"] == "spline"


def test_lines_are_drawn_on_the_view():
    from spt.digitize import CAMERA, LINE_COLOR, draw_lines

    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    img = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    draw_lines(img, calib, CAMERA, [("g", np.array([[-50, 0, 500], [50, 0, 500], [60, 0, -100]], float))])
    y = round(K[1, 2])
    x = round(K[0, 2])  # the middle of the first piece (the piece behind the camera is left out)
    assert tuple(img[y, x]) == LINE_COLOR
