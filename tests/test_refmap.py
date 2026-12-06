"""Reference maps: printed boards and loose markers linked into the reference board's frame."""

import json

import cv2
import numpy as np
import pytest
from synth import K, SIZE, look_at, rot

from spt import refmap
from spt.markermap import MarkerMap, locate
from spt.pose import Pose
from spt.refmap import ROOT, RefMapSession, build_map, catalog, enough, locate_map

SIZES = {103: 75.0, 107: 50.0, 116: 35.0, 136: 25.0}
CALIB = type("C", (), {"camera_matrix": K, "dist_coeffs": np.zeros(5)})()
FLAT = np.diag([1.0, -1.0, -1.0])  # a marker lying in the board's plane, facing the same way


def truth() -> MarkerMap:
    """The pieces where they really are, in the reference board's frame (x right, y down,
    z into the board): a raised, turned target board and markers around, a little tilted."""
    m = catalog(SIZES)
    places = {"b:target": (rot(3, -4, 8), [260.0, 10.0, -12.0]),
              "m103": (rot(6, 0, 20) @ FLAT, [-90.0, 60.0, 0.0]),
              "m107": (rot(-5, 8, -30) @ FLAT, [100.0, 230.0, -6.0]),
              "m116": (rot(0, -7, 45) @ FLAT, [330.0, 210.0, 0.0]),
              "m136": (rot(9, 4, 0) @ FLAT, [470.0, 60.0, -4.0])}
    for k, (R, t) in places.items():
        m.elements[k].R, m.elements[k].t = R, np.array(t)
    return m


def seen(true_map, cam: Pose, rng, noise=0.1) -> dict:
    """What a camera at `cam` (map -> camera) observes: corners inside the picture, of
    pieces facing it."""
    obs = {}
    for k, e in true_map.elements.items():
        idx = np.arange(len(e.local))
        pts = e.points()
        R, t = cam.R @ e.R, cam.R @ e.t + cam.t
        facing = -(R[:, 2] if e.kind == "marker" else -R[:, 2]) @ (pts.mean(0) @ cam.R.T + cam.t)
        if facing <= 0:
            continue
        px, _ = cv2.projectPoints(pts, cv2.Rodrigues(cam.R)[0], cam.t, K, None)
        px = px.reshape(-1, 2) + rng.normal(0, noise, (len(pts), 2))
        inside = (px[:, 0] > 5) & (px[:, 0] < SIZE[0] - 5) & (px[:, 1] > 5) & (px[:, 1] < SIZE[1] - 5)
        if e.kind == "marker" and not inside.all():
            continue
        if e.kind == "board" and inside.sum() < 6:
            continue
        obs[k] = (idx[inside], px[inside])
    return obs


def cameras(rng, n=36):
    """Views along the layout: each sees part of it, so pieces link through others."""
    out = []
    for i in range(n):
        centre = np.array([-60.0 + 540.0 * (i % 12) / 11, 60.0 + 100.0 * ((i // 12) % 2), 0.0])
        R, t = look_at(centre, rng.uniform(-25, 25), rng.uniform(-25, 25), rng.uniform(420, 560))
        out.append(Pose(R, t))
    return out


def run(session, true_map, rng, n=36):
    states = []
    for cam in cameras(rng, n):
        for _ in range(5):  # held still for a moment
            states.append(session.update(seen(true_map, cam, rng)).state)
        session.update({})  # moved on
    return states


def test_pieces_link_through_each_other_and_the_map_matches_the_truth(tmp_path):
    rng = np.random.default_rng(3)
    real = truth()
    s = RefMapSession(CALIB, sizes=SIZES)
    states = run(s, real, rng)
    assert "kept" in states and "holding" in states
    assert set(s.map.elements) == set(real.elements)  # every piece linked, the far ones through others
    for k, e in s.map.elements.items():  # linked: within a few mm before the bundle adjustment
        assert np.sqrt(np.mean(np.sum((e.points() - real.elements[k].points()) ** 2, 1))) < 4.0, k
    out = tmp_path / f"test{refmap.SUFFIX}"
    lines = build_map(s, out, "synthetic")
    built = MarkerMap.load(out)
    assert built.extras["kind"] == "reference" and np.allclose(built.elements[ROOT].R, np.eye(3))
    for k, e in built.elements.items():  # measured: the reference board's frame, sub-mm
        err = np.sqrt(np.mean(np.sum((e.points() - real.elements[k].points()) ** 2, 1)))
        assert err < 0.5, (k, err)
    assert any("target board" in ln for ln in lines) and (tmp_path / "test_views.json").exists()
    # The map places the camera from pieces far from the reference board.
    cam = cameras(np.random.default_rng(9), 12)[11]
    obs = {k: v for k, v in seen(real, cam, np.random.default_rng(1)).items() if k in ("m116", "m136", "b:target")}
    assert ROOT not in obs and len(obs) >= 2
    pose = locate_map(built, obs, CALIB)
    assert np.linalg.norm(pose.t - cam.t) < 1.0


def test_one_small_marker_is_not_enough_a_board_or_two_markers_are():
    m = truth()
    four = (np.arange(4), np.zeros((4, 2)))
    assert not enough(m, {"m136": four})
    assert enough(m, {"m136": four, "m116": four})
    assert enough(m, {"b:target": (np.arange(6), np.zeros((6, 2)))})
    assert not enough(m, {"b:target": (np.arange(5), np.zeros((5, 2)))})


def test_a_piece_seen_alone_or_never_with_mapped_ones_is_not_linked():
    rng = np.random.default_rng(4)
    real = truth()
    s = RefMapSession(CALIB, sizes=SIZES)
    cam = cameras(rng, 12)[11]  # the far end: no reference board in view
    states = [s.update(seen(real, cam, rng)).state for _ in range(6)]
    assert "kept" in states
    thin, unlinked = s.coverage()
    assert set(s.map.elements) == {ROOT} and unlinked and ROOT in thin
    with pytest.raises(ValueError, match="only the reference board"):
        build_map(s, refmap.map_path("x"), "synthetic")


def test_the_printed_loose_markers_come_from_the_sheet_file(tmp_path, monkeypatch):
    from spt import paths

    monkeypatch.setattr(paths, "MARKERS_PRINT", tmp_path)
    (tmp_path / "loose_markers.json").write_text(json.dumps({"sizes_mm": {"100": 165, "136": 25}}))
    m = catalog()
    assert m.elements["m100"].size == 165 and m.elements["m136"].size == 25
    assert {"b:reference", "b:target"} <= set(m.elements)


def test_a_marker_seen_only_head_on_waits_for_a_view_that_tells_its_two_solutions_apart():
    s = RefMapSession(CALIB, sizes=SIZES)
    true = Pose(FLAT, np.array([100.0, 50.0, 0.0]))
    mirror = Pose(rot(0, 30, 0) @ FLAT, np.array([100.0, 50.0, 0.0]))  # the flipped tilt
    cands = [(v, p) for v in range(3) for p in (true, mirror)]
    assert s._agreed("m136", cands) is None  # a tie: same support for both
    chosen = s._agreed("m136", cands + [(3, true)])  # one view from another angle settles it
    assert chosen is not None and np.allclose(chosen.t, true.t) and np.allclose(chosen.R, true.R, atol=1e-6)


def test_a_removed_piece_rejoins_only_once_it_is_placed_somewhere_else():
    rng = np.random.default_rng(3)
    real = truth()
    s = RefMapSession(CALIB, sizes=SIZES)
    run(s, real, rng)
    assert "b:target" in s.map.elements
    s.remove("b:target")
    with pytest.raises(ValueError, match="origin"):
        s.remove(ROOT)
    assert "b:target" not in s.map.elements and all("b:target" not in v for v in s.views)
    run(s, real, rng, n=12)  # still where it was: stays out
    assert "b:target" not in s.map.elements
    moved = truth()
    moved.elements["b:target"].t = moved.elements["b:target"].t + np.array([0.0, 60.0, 0.0])  # reused elsewhere
    run(s, moved, rng, n=12)
    assert "b:target" in s.map.elements
    err = np.sqrt(np.mean(np.sum((s.map.elements["b:target"].points() - moved.elements["b:target"].points()) ** 2, 1)))
    assert err < 4.0


def test_pieces_info_and_removing_from_a_saved_map(tmp_path):
    m = truth()
    info = refmap.pieces_info(m)
    assert info[0]["key"] == ROOT and info[0]["origin"] and info[1]["name"] == "target board"
    assert [x["name"] for x in info[2:]] == ["103", "107", "116", "136"]
    assert info[-1]["size"] == "25 mm" and info[1]["size"] == "25 mm squares"
    path = tmp_path / f"m{refmap.SUFFIX}"
    m.save(path)
    refmap.remove_piece(path, "m116")
    assert "m116" not in MarkerMap.load(path).elements
    with pytest.raises(ValueError, match="origin"):
        refmap.remove_piece(path, ROOT)


def test_a_removed_piece_is_kept_aside_and_can_be_put_back_also_after_a_restart(tmp_path):
    rng = np.random.default_rng(3)
    real = truth()
    s = RefMapSession(CALIB, sizes=SIZES)
    run(s, real, rng)
    where = s.map.elements["m116"].points()
    s.remove("m116")
    path = tmp_path / f"m{refmap.SUFFIX}"
    s.map.save(path)
    again = RefMapSession(CALIB, MarkerMap.load(path), sizes=SIZES)  # a new session from the saved map
    assert "m116" in again.removed and "m116" not in again.map.elements
    run(again, real, rng, n=12)  # still in place: still ignored
    assert "m116" not in again.map.elements
    again.put_back("m116")
    assert np.allclose(again.map.elements["m116"].points(), where) and "m116" not in again.removed
    assert "m116" not in again.map.extras.get("removed", {})


def test_a_removed_piece_measured_a_few_mm_off_is_still_known_at_its_old_place():
    """Learned from one camera position, a piece's place can be a few mm off: from
    another position it projects several px away, yet it is still where it was."""
    rng = np.random.default_rng(3)
    real = truth()
    s = RefMapSession(CALIB, sizes=SIZES)
    run(s, real, rng)
    s.remove("m116")
    s.removed["m116"] = s.removed["m116"] + np.array([4.0, -3.0, 5.0])  # remembered a little off
    cam = cameras(np.random.default_rng(9), 12)[8]
    obs = seen(real, cam, np.random.default_rng(1))
    assert "m116" in obs
    pose = locate_map(s.map, obs, CALIB)
    proj, _ = cv2.projectPoints(s.removed["m116"], cv2.Rodrigues(pose.R)[0], pose.t, K, None)
    assert np.max(np.linalg.norm(proj.reshape(-1, 2) - obs["m116"][1], axis=1)) > 4.0  # off on the picture
    assert s._at_removed_place("m116", obs["m116"], pose)  # but measured: still where it was
    run(s, real, rng, n=12)
    assert "m116" not in s.map.elements and "m116" not in s.coverage()[1]


def test_a_piece_off_from_the_others_is_left_out_instead_of_pulling_the_pose():
    """One piece's place in the map ~15 mm off (learned with its tilt flipped, or moved):
    the pose comes from the others, so covering pieces doesn't move every point."""
    real = truth()
    cam = cameras(np.random.default_rng(9), 12)[5]
    obs = seen(real, cam, np.random.default_rng(1))
    assert {"m107", "m116", "b:target"} <= set(obs)
    left: list[str] = []
    good = locate_map(real, obs, CALIB, left)
    X = np.array([200.0, 150.0, -20.0])  # a point measured among the pieces
    moved = lambda pose: np.linalg.norm(pose.inverse().apply(cam.apply(X)) - X)  # noqa: E731
    assert not left and moved(good) < 0.3
    off = truth()
    off.elements["m107"].R = rot(25, 0, 0) @ off.elements["m107"].R  # tilted the wrong way...
    off.elements["m107"].t = off.elements["m107"].t + np.array([0.0, 5.0, 12.0])  # ...and off in depth
    pulled = locate(off, {k: v for k, v in obs.items() if k in off.elements}, CALIB)
    assert moved(pulled) > 1.0  # one PnP over everything: the point moves
    pose = locate_map(off, obs, CALIB, left)
    assert left == ["m107"] and moved(pose) < 0.3


# -- groups: markers held rigidly together (a printed sheet kept whole) ------------------
SHEET = {i: 50.0 for i in range(107, 116)}  # the 50 mm page: 3 x 3


def sheet_truth(R=None, t=(150.0, 260.0, -5.0)) -> MarkerMap:
    """The reference board, and the 50 mm sheet lying flat by it as printed."""
    m = catalog(SHEET)
    m.elements.pop("b:target")
    pts = refmap.printed_layout(list(SHEET), SHEET)
    R = (rot(0, 0, 10) @ FLAT) if R is None else R
    for j, i in enumerate(SHEET):
        corners = (pts[4 * j:4 * j + 4] - pts.mean(0)) @ R.T + np.array(t)
        m.elements.pop(f"m{i}")
        m.add_marker(i, 50.0, corners)
    return m


def test_the_printed_layout_is_the_sheet_as_printed():
    from spt import markersheet

    pts = refmap.printed_layout([107, 108, 110], SHEET).reshape(-1, 4, 3)
    pitch = 50.0 + 2 * markersheet.quiet(50.0)
    assert np.allclose(pts[1, 0] - pts[0, 0], [pitch, 0, 0])  # 108 right of 107
    assert np.allclose(pts[2, 0] - pts[0, 0], [0, -pitch, 0])  # 110 below (y up)
    assert np.allclose(pts[0] - pts[0, 0], [[0, 0, 0], [50, 0, 0], [50, -50, 0], [0, -50, 0]])  # TL TR BR BL
    assert refmap.printed_layout([107, 116], {107: 50.0, 116: 35.0}) is None  # two sheets


def test_grouping_a_sheet_places_a_member_measured_wrong_by_the_print(tmp_path):
    real = sheet_truth()
    m = real.copy()
    m.elements["m109"].t = m.elements["m109"].t + np.array([0.0, 6.0, 14.0])  # learned off
    key, lines = refmap.make_group(m, [f"m{i}" for i in SHEET], SHEET)
    assert key == "g:107-115" and "as printed" in lines[0] and "109" in lines[1]
    g = m.elements[key]
    assert g.kind == "group" and not any(f"m{i}" in m.elements for i in SHEET)
    want = np.vstack([real.elements[f"m{i}"].points() for i in SHEET])
    assert np.abs(g.points() - want).max() < 3.0  # 109 back on its sheet; the rest barely moved
    j = list(SHEET).index(109)
    assert np.linalg.norm(g.points()[4 * j:4 * j + 4] - real.elements["m109"].points(), axis=1).max() < 3.0
    path = tmp_path / f"g{refmap.SUFFIX}"
    m.save(path)
    again = MarkerMap.load(path).elements[key]
    assert np.allclose(again.points(), g.points(), atol=1e-3) and again.group["layout"] == "printed"
    info = {r["key"]: r for r in refmap.pieces_info(m)}
    assert info[key]["name"] == "group 107-115" and len(info[key]["members"]) == 9
    mb = info[key]["members"][j]  # each marker's own centre, for the list
    assert mb["name"] == "109" and np.allclose(mb["xyz"], g.points()[4 * j:4 * j + 4].mean(0), atol=0.06)


def test_markers_cut_apart_are_grouped_where_they_were_measured():
    m = sheet_truth()
    m.elements["m115"].t = m.elements["m115"].t + np.array([80.0, 0.0, 0.0])  # not where the print has it
    m.elements["m113"].t = m.elements["m113"].t + np.array([0.0, 90.0, 0.0])
    before = np.vstack([m.elements[k].points() for k in ("m113", "m114", "m115")])
    key, lines = refmap.make_group(m, ["m113", "m114", "m115"], SHEET)
    assert "as measured" in lines[0] and m.elements[key].group["layout"] == "measured"
    assert np.allclose(m.elements[key].points(), before)
    refmap.ungroup(m, key)
    assert np.allclose(m.elements["m115"].points(), before[8:])


def test_a_group_is_observed_and_located_as_one_piece():
    real = sheet_truth()
    m = real.copy()
    key, _ = refmap.make_group(m, [f"m{i}" for i in SHEET], SHEET)
    cam = Pose(*look_at(np.array([100.0, 150.0, 0.0]), 10, -15, 600))
    obs = seen(real, cam, np.random.default_rng(2))
    grouped = refmap.group_obs(obs, refmap.groups_of(m))
    assert key in grouped and not any(k.startswith("m1") for k in grouped)
    assert len(grouped[key][0]) == 36
    assert set(refmap.split_obs(grouped, refmap.groups_of(m))) == set(obs)
    only_sheet = {key: grouped[key]}
    assert refmap.enough(m, only_sheet)  # a whole sheet places the camera alone, like a board
    pose = locate_map(m, only_sheet, CALIB)
    assert np.linalg.norm(pose.t - cam.t) < 2.0


def test_a_member_out_of_its_group_and_back_and_a_whole_group_moved_while_learning():
    rng = np.random.default_rng(5)
    real = sheet_truth()
    start = real.copy()
    refmap.make_group(start, [f"m{i}" for i in SHEET], SHEET)
    s = RefMapSession(CALIB, start, sizes=SHEET)
    key = "g:107-115"
    s.remove("m111")  # one marker out of the sheet
    assert s.map.elements[key].group["out"] == [111] and "m111" in s.removed
    cam = Pose(*look_at(np.array([100.0, 150.0, 0.0]), 10, -15, 600))
    obs = refmap.group_obs(seen(real, cam, rng), s._groups())
    assert "m111" in obs and len(obs[key][0]) == 32  # observed alone now
    s.put_back("m111")
    assert s.map.elements[key].group["out"] == [] and "m111" not in s.removed
    s.remove(key)  # the whole sheet
    assert key not in s.map.elements and key in s.removed
    moved = sheet_truth(t=(150.0, 330.0, -5.0))  # reused further down
    for i in range(16):
        c = Pose(*look_at(np.array([60.0 + 10 * (i % 4), 200.0, 0.0]), rng.uniform(-20, 20), rng.uniform(-20, 20), 650))
        for _ in range(5):
            s.update(refmap.group_obs(seen(moved, c, rng), s._groups()))
        s.update({})
    assert key in s.map.elements and key not in s.removed
    want = np.vstack([moved.elements[f"m{i}"].points() for i in SHEET])
    assert np.abs(s.map.elements[key].points() - want).max() < 3.0


def test_a_sheet_grouped_while_running_is_measured_from_the_camera_not_its_members_places():
    """Members learned one by one, each a few mm off (depth, from one camera position):
    grouped, the sheet is placed by one fit of all its corners in the views kept."""
    rng = np.random.default_rng(8)
    real = sheet_truth()
    start = real.copy()
    for i in SHEET:
        start.elements[f"m{i}"].t = start.elements[f"m{i}"].t + rng.normal(0, 3.0, 3)
    s = RefMapSession(CALIB, start, sizes=SHEET)
    cam = Pose(*look_at(np.array([100.0, 150.0, 0.0]), 10, -15, 600))  # the camera on a stand
    for _ in range(8):
        s.update(seen(real, cam, rng))
    assert s.views  # kept while still
    key, lines = s.group([f"m{i}" for i in SHEET])
    assert "measured from the camera" in lines[-1]
    want = np.vstack([real.elements[f"m{i}"].points() for i in SHEET])
    assert np.abs(s.map.elements[key].points() - want).max() < 1.5
    left: list[str] = []
    obs = refmap.group_obs(seen(real, cam, rng), s._groups())
    locate_map(s.map, obs, CALIB, left)
    assert not left


# -- the origin, and pieces found moved -----------------------------------------------------
def test_another_board_can_be_the_origin_and_back():
    m = truth()
    m.extras["removed"] = {}
    refmap.take_out(m, "m136")
    before = {k: e.points() for k, e in m.elements.items()}
    removed_before = refmap.removed_pieces(m)["m136"]
    R, t, lines = refmap.set_origin(m, "b:target")
    assert refmap.origin(m) == "b:target" and "origin now" in lines[0]
    assert np.allclose(m.elements["b:target"].R, np.eye(3)) and np.allclose(m.elements["b:target"].t, 0, atol=1e-9)
    for k, e in m.elements.items():  # everything moved by the same rigid change: the layout is the same
        assert np.allclose(e.points(), before[k] @ R.T + t)
    assert np.allclose(refmap.removed_pieces(m)["m136"], removed_before @ R.T + t)
    info = refmap.pieces_info(m)
    assert info[0]["key"] == "b:target" and info[0]["origin"] and not info[1]["origin"]
    with pytest.raises(ValueError, match="origin"):
        refmap.take_out(m, "b:target")
    refmap.take_out(m, ROOT)  # the old origin is an ordinary piece now
    refmap.put_back(m, ROOT)
    with pytest.raises(ValueError, match="board or a group"):
        refmap.set_origin(m, "m103")
    refmap.set_origin(m, ROOT)  # back: as before
    for k, e in m.elements.items():
        assert np.allclose(e.points(), before[k], atol=1e-6)
    # A camera placed by the map in the new frame: the same camera, seen from the new origin.
    cam = cameras(np.random.default_rng(9), 12)[5]
    obs = seen(truth(), cam, np.random.default_rng(1))
    refmap.set_origin(m, "b:target")
    pose = locate_map(m, obs, CALIB)
    X = np.array([200.0, 150.0, -20.0])  # a point, old frame
    assert np.linalg.norm(pose.inverse().apply(cam.apply(X)) - (R @ X + t)) < 0.3


def test_a_moved_piece_is_reported_with_how_far_and_two_pieces_alone_are_a_conflict():
    real = truth()
    moved = truth()
    moved.elements["b:target"].t = moved.elements["b:target"].t + np.array([0.0, 20.0, 0.0])  # bumped 20 mm
    cam = cameras(np.random.default_rng(9), 12)[5]
    obs = seen(moved, cam, np.random.default_rng(1))
    left, report = [], {}
    locate_map(real, obs, CALIB, left, report=report)
    assert left == ["b:target"] and abs(report["moved_mm"]["b:target"] - 20.0) < 2.0
    assert "conflict" not in report  # the others agree: it is the target board that moved
    pair = {}
    locate_map(real, {ROOT: seen(real, cam, np.random.default_rng(2))[ROOT], "b:target": obs["b:target"]}, CALIB,
               [], report=pair)
    assert sorted(pair["conflict"]) == sorted([ROOT, "b:target"])  # one against one: which moved?
