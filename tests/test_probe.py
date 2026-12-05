import cv2
import numpy as np
import pytest

from spt.calibration import CameraCalibration
from spt.detect import BoardDetector
from spt.pivot import rotation_spread, solve_pivot, solve_pivot_robust, tilt_spread
from spt.pose import Pose, estimate_pose
from spt.probe import ProbeSpec, screen_image, screen_probe

from synth import K, SIZE, render, rot

TIP = np.array([29.9, -60.2, 15.0])  # probe frame, like the S23 + pencil
PIVOT = np.array([20.0, -10.0, 420.0])  # camera frame


def poses_about_pivot(angles, tip=TIP, pivot=PIVOT):
    """Probe poses with the tip held at the pivot: R @ tip + t = pivot."""
    base = np.eye(3)  # board facing the camera; the tip (negative y) points up in the image
    out = []
    for rx, ry, rz in angles:
        R = rot(rx, ry, rz) @ base
        out.append(Pose(R, pivot - R @ tip))
    return out


ANGLES = [(rx, ry, rz) for rx in (-20, 0, 20) for ry in (-25, 0, 25) for rz in (-10, 10)]


def test_exact_poses_recover_tip_and_pivot():
    r = solve_pivot(poses_about_pivot(ANGLES))
    assert np.allclose(r.tip, TIP, atol=1e-6)
    assert np.allclose(r.pivot, PIVOT, atol=1e-6)
    assert r.rms_mm < 1e-6
    assert r.spread_deg > 20


def test_noisy_poses_and_outlier_rejection():
    rng = np.random.default_rng(1)
    poses = poses_about_pivot(ANGLES)
    noisy = [Pose(p.R, p.t + rng.normal(0, 0.2, 3)) for p in poses]
    noisy[3] = Pose(noisy[3].R, noisy[3].t + np.array([8.0, 0, 0]))  # tip slipped
    plain = solve_pivot(noisy)
    robust, keep = solve_pivot_robust(noisy)
    assert 3 not in keep
    assert np.linalg.norm(robust.tip - TIP) < np.linalg.norm(plain.tip - TIP)
    assert np.linalg.norm(robust.tip - TIP) < 0.6


def test_needs_rotation_to_be_determined():
    same = poses_about_pivot([(0, 0, 0)] * 5)
    r = solve_pivot(same)
    assert r.spread_deg < 1e-6
    assert r.condition > 1e6  # one orientation cannot separate tip from pivot


def test_tilt_spread_ignores_twist_about_the_tip_line():
    """Twisting about the tip-to-probe line pins the tip only across that line: a
    pivot needs tilt. Twist alone gives a large rotation spread but no tilt."""
    tip = np.array([0.0, 0.0, -80.0])  # prism probe: tip on its axis (z)
    twist = poses_about_pivot([(0, 0, rz) for rz in (0, 60, 120, 180)], tip=tip)
    assert rotation_spread(twist) > 80
    assert tilt_spread(twist, tip) < 1e-6
    tilted = poses_about_pivot([(0, 0, 0), (20, 0, 0), (0, 0, 90)], tip=tip)
    assert tilt_spread(tilted, tip) == pytest.approx(2 / 3 * 20, abs=1.0)  # 20 deg apart, mean in between
    assert solve_pivot(twist + tilted).tilt_deg == pytest.approx(tilt_spread(twist + tilted, tip), abs=1e-6)


def test_rotation_spread():
    assert rotation_spread(poses_about_pivot([(0, 0, 0), (0, 30, 0)])) == pytest.approx(15, abs=0.1)


def test_screen_probe_layout_and_round_trip(tmp_path):
    p = screen_probe("s23", 1080, 2340, 25.4 / 425)
    assert p.screen["square_px"] == 250
    assert p.screen["origin_px"] == [40, 170]
    assert p.board.square_mm == pytest.approx(250 * 25.4 / 425)
    img = screen_image(p)
    assert img.shape == (2340, 1080)
    det = BoardDetector(p.board).detect(img)
    assert len(det) == p.board.corner_count
    p.tip.guess = [1.0, 2.0, 3.0]
    path = tmp_path / "p.probe.json"
    p.save(path)
    q = ProbeSpec.load(path)
    assert q.board == p.board and q.tip.guess == [1.0, 2.0, 3.0] and q.screen == p.screen
    m = q.with_square_mm(15.1)
    assert m.board.square_mm == 15.1 and m.screen["pitch_mm"] == pytest.approx(15.1 / 250)


def test_rescaling_the_board_rescales_a_calibrated_tip():
    """A pivot calibration done with a wrong board size gives a tip scaled by the
    same factor; rescaling the board must fix both."""
    true_size, wrong_size = 25.4 / 425 * 250, 15.0
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    truth = screen_probe("s23", 1080, 2340, 25.4 / 425)
    wrong = truth.with_square_mm(wrong_size)
    detector = BoardDetector(wrong.board)
    est = []
    for pose in poses_about_pivot(ANGLES, pivot=np.array([0.0, -80.0, 380.0])):
        img = render([(truth.board, pose.R, pose.t)], px_per_mm=12)  # the real board
        est.append(estimate_pose(detector, detector.detect(img), calib))  # measured with the wrong size
    r, _ = solve_pivot_robust(est)
    assert np.allclose(r.tip, TIP * wrong_size / true_size, atol=1.0)
    wrong.tip.offset = r.tip.tolist()
    fixed = wrong.with_square_mm(true_size)
    assert fixed.board.square_mm == pytest.approx(true_size)
    assert np.linalg.norm(np.array(fixed.tip.offset) - TIP) < 1.0


def test_pivot_from_rendered_probe_images():
    """End to end: render the probe board rotating about the tip, detect, estimate
    poses, solve. Checks the probe frame conventions as well as the maths."""
    probe = screen_probe("s23", 1080, 2340, 25.4 / 425)
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    detector = BoardDetector(probe.board)
    est = []
    for pose in poses_about_pivot(ANGLES, pivot=np.array([0.0, -80.0, 380.0])):  # board centred in view
        img = render([(probe.board, pose.R, pose.t)], px_per_mm=12)
        p = estimate_pose(detector, detector.detect(img), calib)
        assert p is not None
        est.append(p)
    r, keep = solve_pivot_robust(est)
    assert np.linalg.norm(r.tip - TIP) < 1.0, r.tip
    assert r.rms_mm < 0.5


def _depth_noisy(poses, rng, sd_depth=0.9, sd_side=0.2):
    """Poses whose translation is noisy mostly along the camera's view (z), like real
    pose estimates."""
    return [Pose(p.R, p.t + rng.normal(0, [sd_side, sd_side, sd_depth])) for p in poses]


def _camera_looking(deg, dist=400.0):
    """World -> camera pose of a camera looking horizontally (direction `deg` about the
    vertical world z) at the world origin from `dist` mm, image down = world down."""
    z = np.array([np.cos(np.radians(deg)), np.sin(np.radians(deg)), 0.0])
    y = np.array([0.0, 0.0, -1.0])
    R = np.vstack([np.cross(y, z), y, z])
    return R, R @ (dist * z)


def test_two_cameras_share_the_tip_and_keep_their_own_pivots():
    """A vertical wand pivoting in a hole, seen by two cameras looking horizontally 70
    deg apart (each in its own frame, as in a real setup). Each camera's depth noise
    leaks into the tip; solved together (shared tip, one pivot each) the tip beats
    either camera alone, because their depth directions differ."""
    rng = np.random.default_rng(7)
    tip = np.array([0.0, 0.0, -80.0])  # probe z up the axis, tip below
    angles = [(rx, ry, rz) for rx in (-25, -10, 10, 25) for ry in (-25, -10, 10, 25) for rz in (0, 90)]
    world = [Pose(rot(*a), -rot(*a) @ tip) for a in angles]  # pivot at the world origin
    (Ra, ta), (Rb, tb) = _camera_looking(0), _camera_looking(70)
    cam_a = [Pose(Ra @ p.R, Ra @ p.t + ta) for p in world]
    cam_b = [Pose(Rb @ p.R, Rb @ p.t + tb) for p in world]
    errs = {"a": [], "b": [], "joint": []}
    for _ in range(80):
        a, b = _depth_noisy(cam_a, rng), _depth_noisy(cam_b, rng)
        errs["a"].append(np.linalg.norm(solve_pivot(a).tip - tip))
        errs["b"].append(np.linalg.norm(solve_pivot(b).tip - tip))
        r = solve_pivot(a + b, groups=[0] * len(a) + [1] * len(b))
        errs["joint"].append(np.linalg.norm(r.tip - tip))
    rms = {k: float(np.sqrt(np.mean(np.square(v)))) for k, v in errs.items()}
    assert rms["joint"] < 0.85 * min(rms["a"], rms["b"]), rms
    r = solve_pivot(cam_a + cam_b, groups=[0] * len(cam_a) + [1] * len(cam_b))  # exact poses
    assert np.allclose(r.tip, tip, atol=1e-6)
    assert np.allclose(r.pivots[0], ta, atol=1e-6) and np.allclose(r.pivots[1], tb, atol=1e-6)
    assert r.pivot is r.pivots[0] and set(r.camera_rms()) == {0, 1}
    assert r.tilt_deg == pytest.approx(tilt_spread(cam_a, tip), abs=1e-6)  # tilt is measured per camera


def test_offset_flags_a_lifted_tip_and_robust_solve_drops_it():
    tip = np.array([0.0, 0.0, 80.0])
    angles = [(rx, ry, 0) for rx in (-20, -10, 0, 10, 20) for ry in (-20, 0, 20)]
    poses = poses_about_pivot(angles, tip=tip)
    r = solve_pivot(poses)
    lifted = poses_about_pivot([(15, 5, 0)], tip=tip, pivot=PIVOT + np.array([0.0, -3.0, 0.0]))[0]
    assert r.offset(poses[0]) < 1e-6
    assert r.offset(lifted) == pytest.approx(3.0, abs=1e-6)
    groups = [0] * len(poses) + [0]
    rr, keep = solve_pivot_robust(poses + [lifted], groups=groups)
    assert len(poses) not in keep and np.allclose(rr.tip, tip, atol=1e-6)
