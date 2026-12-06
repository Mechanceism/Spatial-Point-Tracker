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
