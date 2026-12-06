"""Projects: point lists, captures, the 3-point frame, CSV in and out."""

import csv

import numpy as np
import pytest
from synth import rot

from spt.project import Capture, Project, frame_from_points, list_projects


def cap(xyz, spread=0.1):
    return Capture(list(map(float, xyz)), spread, 15, "2026-12-05 16:00:00", "cam", "hex30", "ball r5", "s1")


def test_three_point_frame_recovers_a_known_placement():
    # The object's frame sits in the reference frame turned and moved; three of its
    # points measured there must give back the object coordinates of any other point.
    R_true = rot(10, -20, 35)
    o_true = np.array([120.0, -40.0, 300.0])
    to_ref = lambda p: R_true.T @ np.asarray(p, float) + o_true  # object -> reference
    R, o = frame_from_points(to_ref([0, 0, 0]), to_ref([500, 0, 0]), to_ref([200, 300, 0]))
    other = np.array([123.0, -45.0, 67.0])
    assert np.allclose(R @ (to_ref(other) - o), other, atol=1e-9)
    assert np.allclose(R, R_true, atol=1e-12)


def test_three_point_frame_needs_three_spread_points():
    with pytest.raises(ValueError, match="too close"):
        frame_from_points(np.zeros(3), np.array([0.5, 0, 0]), np.array([0, 100.0, 0]))
    with pytest.raises(ValueError, match="on the x axis"):
        frame_from_points(np.zeros(3), np.array([100.0, 0, 0]), np.array([300.0, 0, 0]))


def test_point_list_csv_capture_order_and_saving(tmp_path):
    p = Project.create("Test part", tmp_path)
    with pytest.raises(ValueError, match="exists"):
        Project.create("Test part", tmp_path)
    added = p.import_csv("﻿Name,Group,x,y,z\nfl_upper,front left,0,0,0\nfl_lower,front left,,,\n"
                         "fl_tie,front left,10,20,30\nfl_upper,dup,,,\n")
    assert added == ["fl_upper", "fl_lower", "fl_tie"]
    assert p.point("fl_tie").nominal == [10.0, 20.0, 30.0] and p.point("fl_lower").nominal is None
    with pytest.raises(ValueError, match="name"):
        p.import_csv("a,b\n1,2\n")
    assert p.current == "fl_upper"
    assert p.record("fl_upper", cap([1, 2, 3])) == "fl_lower"
    assert p.record("fl_tie", cap([4, 5, 6])) == "fl_lower"  # skipping ahead: back to the gap
    p.record("fl_tie", cap([4.1, 5, 6]))  # a re-capture replaces what is used
    assert p.point("fl_tie").xyz[0] == pytest.approx(4.1) and len(p.point("fl_tie").captures) == 2
    p.drop_last_capture("fl_tie")
    assert p.point("fl_tie").xyz[0] == pytest.approx(4.0) and p.current == "fl_tie"

    again = Project.load(p.folder)
    assert [x.name for x in again.points] == ["fl_upper", "fl_lower", "fl_tie"]
    assert again.point("fl_upper").captures[0].probe == "hex30" and again.current == "fl_tie"
    assert list_projects(tmp_path) == ["Test part"]
    assert p.add_point().name == "P1" and p.add_point("  ").name == "P2"  # no name needed
    # The overlay: captured points not hidden by their eye (the current one marked).
    assert [n for n, _, _ in p.overlay_points()] == ["fl_upper", "fl_tie"]
    p.set_hidden("fl_upper", True)
    assert [(n, cur) for n, _, cur in p.overlay_points()] == [("fl_tie", True)]
    assert Project.load(p.folder).point("fl_upper").hidden and p.table()[0]["hidden"]


def test_three_point_frame_in_the_project_and_export(tmp_path):
    p = Project.create("part", tmp_path)
    for name in ("origin", "front", "left", "hardpoint"):
        p.add_point(name)
    p.point("hardpoint").nominal = [100.0, 50.0, 20.0]
    R_true, o_true = rot(0, 0, 90), np.array([10.0, 20.0, 0.0])
    to_ref = lambda q: R_true.T @ np.asarray(q, float) + o_true
    p.set_frame("origin", "front", "left")
    p.record("origin", cap(to_ref([0, 0, 0])))
    with pytest.raises(ValueError, match="capture front"):
        p.export_csv()
    # Until the frame's points are captured, the table shows reference coordinates.
    assert p.table()[0]["xyz"] == pytest.approx(to_ref([0, 0, 0]).tolist(), abs=1e-3)
    p.record("front", cap(to_ref([400, 0, 0])))
    p.record("left", cap(to_ref([0, 300, 0])))
    p.record("hardpoint", cap(to_ref([100.5, 50, 19])))
    row = p.table()[3]
    assert row["xyz"] == pytest.approx([100.5, 50, 19], abs=1e-6)
    assert row["deviation_mm"] == pytest.approx([0.5, 0, -1], abs=1e-6)
    out = p.export_csv(tmp_path / "out.csv")
    rows = list(csv.DictReader(open(out)))
    assert rows[3]["name"] == "hardpoint" and rows[3]["frame"] == "3-point"
    assert float(rows[3]["x"]) == pytest.approx(100.5) and float(rows[3]["dev_z"]) == pytest.approx(-1)

    with pytest.raises(ValueError, match="defines the 3-point frame"):
        p.remove_point("origin")
    p.rename_point("origin", "datum")
    assert p.frame["origin"] == "datum"
    p.set_frame(None)  # back to the reference board's frame
    assert p.table()[3]["xyz"] == pytest.approx(to_ref([100.5, 50, 19]).tolist(), abs=1e-3)
    with pytest.raises(ValueError, match="three different"):
        p.set_frame("datum", "datum", "left")


def test_a_nan_capture_is_refused_and_an_old_one_ignored(tmp_path):
    p = Project.create("nan", tmp_path)
    p.add_point("a")
    with pytest.raises(ValueError, match="not a number"):
        p.record("a", cap([float("nan"), 0, 0]))
    p.point("a").captures.append(cap([float("nan"), 0, 0]))  # as in a file written before the guard
    assert p.table()[0]["xyz"] is None
    p.record("a", cap([1, 2, 3]))
    p.point("a").captures.append(cap([float("nan"), 0, 0]))
    assert p.table()[0]["xyz"] == [1.0, 2.0, 3.0]


def test_confidence_levels():
    from spt.project import confidence
    assert confidence(cap([0, 0, 0], spread=0.2))["level"] == "high"
    assert confidence(cap([0, 0, 0], spread=1.0))["level"] == "medium"
    assert confidence(cap([0, 0, 0], spread=3.0))["level"] == "low"
    few = cap([0, 0, 0], spread=0.1)
    few.frames = 2
    assert confidence(few)["level"] == "low"  # too few frames to trust the scatter
    joined = cap([0, 0, 0], spread=0.1)
    joined.joined = True
    assert confidence(joined)["level"] == "medium" and "without the board" in confidence(joined)["detail"]


def test_typed_coordinates_follow_the_three_point_frame(tmp_path):
    p = Project.create("typed", tmp_path)
    for name in ("origin", "front", "left", "hp"):
        p.add_point(name)
    R_true, o_true = rot(0, 0, 90), np.array([10.0, 20.0, 0.0])
    to_ref = lambda q: R_true.T @ np.asarray(q, float) + o_true
    p.record("origin", cap(to_ref([0, 0, 0])))
    p.record("front", cap(to_ref([400, 0, 0])))
    p.record("left", cap(to_ref([0, 300, 0])))
    p.record("hp", cap(to_ref([100, 50, 20])))
    p.set_frame("origin", "front", "left")
    p.set_coordinate("hp", "z", 25)  # typed in the project's frame
    assert p.table()[3]["xyz"] == pytest.approx([100, 50, 25], abs=1e-3)
    assert p.point("hp").capture.tip == "manual" and p.table()[3]["confidence"]["level"] == "typed"
    p.set_frame(None)
    assert p.table()[3]["xyz"] == pytest.approx(to_ref([100, 50, 25]).tolist(), abs=1e-3)
    with pytest.raises(ValueError, match="axis"):
        p.set_coordinate("hp", "w", 1)


def test_remove_several_points_is_all_or_none(tmp_path):
    p = Project.create("many", tmp_path)
    for name in ("a", "b", "c", "d"):
        p.add_point(name)
    p.record("a", cap([0, 0, 0]))
    p.record("b", cap([100, 0, 0]))
    p.record("c", cap([0, 100, 0]))
    p.set_frame("a", "b", "c")
    with pytest.raises(ValueError, match="defines the 3-point frame"):
        p.remove_points(["d", "a"])
    assert [q.name for q in p.points] == ["a", "b", "c", "d"]  # nothing removed
    p.set_frame(None)
    p.remove_points(["d", "a"])
    assert [q.name for q in Project.load(p.folder).points] == ["b", "c"]


def test_waiting_captures_join_with_the_board_pose(tmp_path):
    p = Project.create("wait", tmp_path)
    p.add_point("a")
    p.record("a", cap([1, 2, 3]))
    p.add_point("w")
    R, t = rot(10, -20, 30), np.array([50.0, -30.0, 600.0])
    board_xyz = np.array([12.0, 34.0, 5.0])
    pend = cap((R @ board_xyz + t).tolist())
    pend.frame, pend.pending = "camera: test", True
    p.record("w", pend)  # a pending capture may differ from the base frame
    assert p.point("w").xyz is None and p.table()[1]["waiting_xyz"] is not None
    assert [n for n, _ in p.waiting_points()] == ["w"]
    assert p.join_waiting(R, t) == ["w"]
    assert p.point("w").xyz == pytest.approx(board_xyz, abs=1e-3)
    assert p.waiting_points() == [] and p.point("w").capture.joined
    p.add_point("x")
    pend2 = cap([0, 0, 500])
    pend2.frame, pend2.pending = "camera: test", True
    p.record("x", pend2)
    assert p.drop_waiting() == ["x"] and p.point("x").captures == []


def test_undo_and_redo_the_point_list(tmp_path):
    p = Project.create("Undo", tmp_path)
    assert p.undo() is None and p.undo_label() is None
    p.add_point()
    p.add_point()
    p.record("P1", cap([1, 2, 3]))
    p.rename_point("P2", "corner")
    with pytest.raises(ValueError):
        p.rename_point("P1", "corner")  # refused: not an undo step
    assert p.undo_label() == "rename P2 to corner"
    assert p.undo() == "rename P2 to corner" and [x.name for x in p.points] == ["P1", "P2"]
    assert p.undo() == "capture P1" and p.point("P1").xyz is None
    assert Project.load(p.folder).point("P1").xyz is None  # saved
    assert p.redo_label() == "capture P1"
    assert p.redo() == "capture P1" and np.allclose(p.point("P1").xyz, [1, 2, 3])
    p.remove_points(["P1"])  # a new edit: nothing to redo
    assert p.redo_label() is None and p.redo() is None
    assert p.undo() == "remove P1" and np.allclose(p.point("P1").xyz, [1, 2, 3])
    with p.quietly():
        p.set_coordinate("P1", "x", 9.0)  # part of a bigger change: no step of its own
    assert p.undo_label() == "capture P1"
    with pytest.raises(ValueError, match="undo it in the UI"):  # a piece change needs the UI server
        p.remember_piece_edit("remove 136", ("remove", "m136"), ("restore", "m136"))
        p.undo()
    assert p.undo_label() == "remove 136"


def test_undo_tree_keeps_branches_and_jumps_to_any_edit(tmp_path, monkeypatch):
    from spt import project as project_mod

    p = Project.create("tree", tmp_path)
    names = lambda: [x.name for x in p.points]
    p.add_point("a")
    p.add_point("b")
    p.add_point("c")
    tree = p.history_tree()
    ids = {n["label"]: n["id"] for n in tree["nodes"]}
    assert tree["at"] == ids["add c"] and tree["nodes"][0]["label"] == "opened"
    p.undo()
    p.undo()  # back to a, then a new edit: a branch (b and c are kept)
    p.add_point("x")
    assert names() == ["a", "x"] and p.redo_label() is None
    by = {n["label"]: n for n in p.history_tree()["nodes"]}
    assert by["add x"]["parent"] == by["add b"]["parent"] == ids["add a"] and "add c" in by
    # Jump to the other branch: undo x, redo b and c.
    assert p.jump(ids["add c"]) == ["undo add x", "redo add b", "redo add c"]
    assert names() == ["a", "b", "c"] and Project.load(p.folder).points[-1].name == "c"
    assert p.jump(0) == ["undo add c", "undo add b", "undo add a"] and names() == []
    assert p.redo() == "add a" and p.redo() == "add b"  # Redo follows the branch last on
    p.jump(by["add x"]["id"])
    assert names() == ["a", "x"]
    p.undo()
    assert p.redo() == "add x"
    with pytest.raises(ValueError, match="gone"):
        p.jump(999)
    # Only the latest edits are kept: old branch tips go first.
    monkeypatch.setattr(project_mod, "UNDO_LIMIT", 4)
    p.add_point("y")
    assert len(p.nodes) - 1 == 4 and "add c" not in {n["label"] for n in p.nodes.values()}
    for n in "zw":
        p.add_point(n)
    assert len(p.nodes) - 1 == 4 and p.undo_label() == "add w"
    while p.undo():
        pass
    assert names() == ["a"]  # as far back as is kept: before "add x" ("add a" is gone)
    assert [n["label"] for n in p.history_tree()["nodes"]] == ["as far back as is kept", "add x", "add y", "add z", "add w"]


def test_groups_of_points_are_listed_together_renamed_and_moved_as_one(tmp_path):
    p = Project.create("groups", tmp_path)
    for name in ("o", "x", "xy", "a", "b", "c", "d"):
        p.add_point(name)
    R_true, o_true = rot(0, 0, 90), np.array([10.0, 20.0, 0.0])
    to_ref = lambda q: R_true.T @ np.asarray(q, float) + o_true
    for name, q in (("o", [0, 0, 0]), ("x", [400, 0, 0]), ("xy", [0, 300, 0]),
                    ("a", [100, 0, 0]), ("c", [120, 0, 0])):
        p.record(name, cap(to_ref(q)))
    p.set_frame("o", "x", "xy")
    assert p.new_group_name() == "group 1"
    assert p.set_group(["c", "a", "d"], p.new_group_name()) == "group 1"
    assert [q.name for q in p.points] == ["o", "x", "xy", "a", "c", "d", "b"]  # together, where the first was
    p.set_group(["b"], "other")
    with pytest.raises(ValueError, match="another group"):
        p.rename_group("other", "group 1")
    p.rename_group("group 1", "left arm")
    assert {q.name for q in p.points if q.group == "left arm"} == {"a", "c", "d"}
    # Turned 90 degrees about z through their centre (110, 0, 0), then shifted up 5 mm: in the 3-point frame.
    assert p.move_points(["a", "c", "d"], (0, 0, 5), "z", 90) == ["a", "c"]  # d not captured: left out
    rows = {r["name"]: r for r in p.table()}
    assert rows["a"]["xyz"] == pytest.approx([110, -10, 5], abs=1e-3)
    assert rows["c"]["xyz"] == pytest.approx([110, 10, 5], abs=1e-3)
    assert "moved by hand" in rows["a"]["confidence"]["detail"] and rows["a"]["captures"] == 2
    with pytest.raises(ValueError, match="3-point frame"):
        p.move_points(["o", "a"], (1, 0, 0))
    p.undo()  # the move
    assert {r["name"]: r for r in p.table()}["a"]["xyz"] == pytest.approx([100, 0, 0], abs=1e-3)
    # From a point to a place (or another point): shifted by the difference, in the project's frame.
    off = p.place({"xyz": [100, 50, 0]}) - p.place({"point": "a"})
    p.move_points(["a", "c"], off.tolist())
    rows = {r["name"]: r for r in p.table()}
    assert rows["a"]["xyz"] == pytest.approx([100, 50, 0], abs=1e-3) and rows["c"]["xyz"] == pytest.approx([120, 50, 0], abs=1e-3)
    with pytest.raises(ValueError, match="isn't captured"):
        p.place({"point": "d"})
    with pytest.raises(ValueError, match="x, y, z"):
        p.place({"xyz": [1, 2]})
    p.undo()
    p.set_group(["a", "c", "d"], "")  # ungroup
    assert {q.name: q.group for q in Project.load(p.folder).points if q.group} == {"b": "other"}
    p.undo()
    assert {q.name for q in p.points if q.group == "left arm"} == {"a", "c", "d"}


def test_group_rows_show_the_centre_and_average_confidence(tmp_path):
    p = Project.create("group rows", root=tmp_path)
    for name, xyz, spread in (("a", (0, 0, 0), 0.2), ("b", (10, 0, 0), 0.6), ("c", None, 0)):
        p.add_point(name)
        if xyz is not None:
            p.record(name, cap(xyz, spread))
    p.set_group(["a", "b", "c"], "g")
    info = p.group_info()["g"]
    assert info["xyz"] == pytest.approx([5, 0, 0]) and info["placed"] == 2 and info["count"] == 3
    assert info["confidence"]["level"] == "high" and "0.40" in info["confidence"]["text"]  # (0.2 + 0.6) / 2
    assert info["line"] is None and info["hidden"] is False
    p.add_point("t")
    p.set_coordinate("t", "x", 3.0)  # typed: no scatter to average
    p.set_group(["t"], "g")
    assert "0.40" in p.group_info()["g"]["confidence"]["text"]
    p.set_group(["a", "b"], "")
    assert p.group_info()["g"]["confidence"]["level"] == "typed"
    p.set_hidden(["c", "t"], True)  # the group's eye
    assert p.group_info()["g"]["hidden"] is True


def test_list_order_drag_and_up_down(tmp_path):
    p = Project.create("order", root=tmp_path)
    for name in "abcdefg":
        p.add_point(name)
    order = lambda: "".join(q.name for q in p.points)
    groups = lambda: {q.name: q.group for q in p.points if q.group}
    p.set_group(["c", "d"], "g")
    p.set_group(["f"], "h")
    assert order() == "abcdefg"
    # Added to a group there is: at its end, whichever way it was in the list.
    p.set_group(["a"], "g")
    assert order() == "bcdaefg" and groups()["a"] == "g"
    n = len(p.nodes)
    p.set_group(["c", "a"], "g")  # in it already: nothing changes
    assert order() == "bcdaefg" and len(p.nodes) == n
    # Up / down: a point within its group; a point in no group passes a whole group.
    assert p.nudge(["c"], step=-1) is False  # first in its group already
    assert p.nudge(["a"], step=-1) and order() == "bcadefg"
    assert p.nudge(["e"], step=-1) and order() == "becadfg"  # past the group
    assert p.nudge(["b", "e"], step=-1) is False  # at the top
    assert p.nudge(groups=["g"], step=-1) and order() == "bcadefg"  # the group past e
    assert p.nudge(groups=["h"], step=1) and order() == "bcadegf"
    # Dragging a row onto a point: before (after) it, in its group (out of theirs if none).
    assert p.move_rows(["b"], to="a", after=True) and order() == "cabdegf" and groups()["b"] == "g"
    assert p.move_rows(["d", "c"], to="g") and order() == "abecdgf"
    assert "c" not in groups() and "d" not in groups()
    assert p.move_rows(["e"], group="h") and order() == "abcdgfe" and groups()["e"] == "h"  # onto a group's header
    assert p.move_rows(["a"], to="a") is False
    with pytest.raises(ValueError, match="isn't in"):
        p.move_rows(["c"], to="f", group="g")
    # A dragged group: before / after a point's block (a group is passed whole).
    assert p.move_group("h", to="a") and order() == "feabcdg"
    assert p.move_group("g", to="f", after=True) is False  # where it is already
    assert p.move_group("g", to="d", after=True) and order() == "fecdabg"
    assert p.move_group("h", to_group="g", after=True) and order() == "cdabfeg"
    assert "".join(q.name for q in Project.load(p.folder).points) == "cdabfeg"  # saved
    p.undo()
    assert order() == "fecdabg"


def test_derived_points_follow_their_points(tmp_path):
    from spt import fits

    p = Project.create("derived", tmp_path)
    ring = {f"r{i}": [50 + 20 * np.cos(a), 10 + 20 * np.sin(a), 5.0] for i, a in enumerate(np.radians([0, 100, 200, 290]))}
    for name, xyz in {"a": [0, 0, 0], "b": [10, 4, 2], **ring, "far": [1, 2, 3]}.items():
        p.add_point(name)
        p.record(name, cap(xyz))
    assert p.derive("midpoint", ["a", "b"]) == ["mid 1"]
    assert p.derive("circle", list(ring)) == ["circle 1"]
    rows = {r["name"]: r for r in p.table()}
    assert rows["mid 1"]["xyz"] == pytest.approx([5, 2, 1]) and rows["mid 1"]["confidence"]["level"] == "derived"
    assert rows["circle 1"]["xyz"] == pytest.approx([50, 10, 5], abs=1e-6)
    assert rows["circle 1"]["derived"]["radius_mm"] == pytest.approx(20) and "r 20.00 mm" in rows["circle 1"]["confidence"]["detail"]
    assert [q.name for q in p.points].index("circle 1") == [q.name for q in p.points].index("r3") + 1  # after its points
    p.record("b", cap([20, 4, 2]))  # b moves: the midpoint follows
    assert {r["name"]: r for r in p.table()}["mid 1"]["xyz"] == pytest.approx([10, 2, 1])
    p.rename_point("b", "bee")
    assert p.point("mid 1").derived["from"] == ["a", "bee"]
    with pytest.raises(ValueError, match="derived"):
        p.set_coordinate("mid 1", "x", 3)
    assert p.derive("midpoint", ["mid 1", "far"]) == ["mid 2"]  # from a derived point too
    again = Project.load(p.folder)
    assert {r["name"]: r for r in again.table()}["mid 2"]["xyz"] == pytest.approx([5.5, 2, 2])
    p.remove_point("far")
    row = {r["name"]: r for r in p.table()}["mid 2"]
    assert row["xyz"] is None and "far is gone" in row["confidence"]["detail"]
    p.undo()
    assert {r["name"]: r for r in p.table()}["mid 2"]["xyz"] == pytest.approx([5.5, 2, 2])
    with pytest.raises(ValueError, match="3 points or more"):
        p.derive("circle", ["a", "bee"])
    n = len(p.points)
    with pytest.raises(ValueError, match="in a line"):
        p.derive("circle", ["a", "bee", "mid 1"])  # a, its midpoint with bee, bee: a line
    assert len(Project.load(p.folder).points) == n  # nothing kept
    with pytest.raises(ValueError, match="in a line"):
        fits.circle(np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0.0]]))
    c, info = fits.sphere(np.array([[30, 0, 0], [0, 30, 0], [0, 0, 30], [-30, 0, 0], [0, 0, -30.0]]) + 7)
    assert c == pytest.approx([7, 7, 7]) and info["radius_mm"] == pytest.approx(30)
