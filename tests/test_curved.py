"""Boards on a curved monitor: bent with the screen, measured where they really are."""

import numpy as np
import pytest
from synth import K, SIZE, look_at, render_screen

from spt.boards import REFERENCE
from spt.calibration import CameraCalibration
from spt.detect import BoardDetector
from spt.display import Scene, make_scene
from spt.measure import PointMeasurer
from spt.pose import estimate_pose

CALIB = CameraCalibration(SIZE, K.copy(), np.zeros(5))
PITCH = 0.31  # a 34" 2560 x 1080 ultrawide (about 800 mm wide)


def test_a_bent_board_keeps_its_length_along_the_screen_and_its_centre():
    spec = REFERENCE.scaled(30.0)
    flat = np.array([[0.0, 0, 0], [105.0, 75, 0], [210.0, 150, 0]])
    bent = type(spec)(**{**spec.__dict__, "bend_mm": 1800.0}).bent(flat)
    assert np.allclose(bent[1], flat[1])  # its centre stays where it was (its frame touches it there)
    assert bent[0, 2] == pytest.approx(-(1800 * (1 - np.cos(105 / 1800))), rel=1e-9)  # the edges come forward
    assert bent[0, 0] > 0 and bent[2, 0] < 210  # the chord is shorter than the length along the screen
    assert np.allclose(spec.bent(flat), flat)  # a flat screen: unchanged


def test_scene_frames_on_a_curved_screen_survive_saving_and_reduce_to_flat(tmp_path):
    curved = make_scene(2560, 1080, PITCH, "measure", curve_mm=1800)
    assert all(b.spec.bend_mm == 1800 for b in curved.boards)
    path = tmp_path / "scene.json"
    curved.save(path)
    again = Scene.load(path)
    assert again.curve_mm == 1800 and again.board("target").spec.bend_mm == 1800
    assert np.allclose(again.truth(), curved.truth())
    flat = make_scene(2560, 1080, PITCH, "measure")
    ref, tgt = flat.board("reference"), flat.board("target")
    old = np.array([*(np.subtract(tgt.origin_px, ref.origin_px) * PITCH), 0.0]) + tgt.spec.corner_xyz(0)
    assert np.allclose(flat.truth(), old)  # the flat formula as before
    assert np.linalg.norm(curved.truth() - flat.truth()) > 5  # the curve moves the target a lot
    touch = make_scene(2560, 1080, PITCH, "touch", curve_mm=1800)
    assert all(v[2] < 0 for v in touch.target_points().values())  # targets to the right come forward


@pytest.mark.parametrize("view", [(0, 0, 0), (12, -15, 40)])
def test_measured_on_a_curved_screen_matches_the_truth_only_when_the_curve_is_known(view):
    rx, ry, shift = view
    curved = make_scene(2560, 1080, PITCH, "measure", curve_mm=1800)
    R, t = look_at(curved.scene_point(1280 + shift, 540), rx, ry, 900)
    img = render_screen(curved, R, t)
    known = PointMeasurer(CALIB, curved.board("reference").spec, curved.board("target").spec)
    res, why = known.measure("v", img)
    assert res is not None, why
    # Bend known: as good as a flat screen from there (one camera's depth error, ~1 mm straight on at 900 mm).
    assert np.linalg.norm(res.point - curved.truth()) < 1.2
    flat = make_scene(2560, 1080, PITCH, "measure")  # the same screen taken as flat
    naive = PointMeasurer(CALIB, flat.board("reference").spec, flat.board("target").spec, max_rms_px=99)
    res_flat, _ = naive.measure("v", img)
    assert np.linalg.norm(res_flat.point - flat.truth()) > 15  # taken as flat: tens of mm off


def test_a_bent_board_pose_fits_its_corners():
    curved = make_scene(2560, 1080, PITCH, "reference", curve_mm=1800)
    b = curved.board("reference")
    R, t = look_at(curved.scene_point(1280, 540), 10, 10, 900)
    img = render_screen(curved, R, t)
    det = BoardDetector(b.spec)
    pose = estimate_pose(det, det.detect(img), CALIB)
    Rb, ob = curved.board_frame(b)
    assert pose.rms_px < 0.3
    assert np.allclose(pose.R, R @ Rb, atol=2e-3) and np.allclose(pose.t, R @ ob + t, atol=1.0)


def test_map_boards_keep_their_bend_and_dictionary(tmp_path):
    import cv2

    from spt import refmap
    from spt.boards import BoardSpec
    from spt.markermap import MarkerMap

    curved = make_scene(2560, 1080, PITCH, "measure", curve_mm=1800)
    m = refmap.root_map(0, "c", curved.board("reference").spec)
    m.add_board(BoardSpec("board180", 5, 4, 25.0, 18.0, 180, dictionary=cv2.aruco.DICT_5X5_250))
    path = tmp_path / f"c{refmap.SUFFIX}"
    m.save(path)
    again = MarkerMap.load(path)
    ref = BoardSpec(**again.elements["b:reference"].board)
    assert ref.bend_mm == 1800 and np.allclose(again.elements["b:reference"].points(), m.elements["b:reference"].points())
    assert BoardSpec(**again.elements["b:board180"].board).dictionary == cv2.aruco.DICT_5X5_250
    flat = refmap.root_map(30.0, "f")
    assert "bend_mm" not in flat.elements["b:reference"].board  # flat maps as before
