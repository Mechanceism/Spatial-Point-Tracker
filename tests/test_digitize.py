import numpy as np
import pytest

from spt.calibration import CameraCalibration
from spt.digitize import DigitizeSession
from spt.display import make_scene
from spt.pose import Pose
from spt.probe import screen_probe

from synth import K, SIZE, look_at, render, rot

TIP = np.array([29.9, -60.2, 15.0])
SCENE = make_scene(1920, 1080, 0.153, "touch")
REF = SCENE.board("reference").spec


def calibrated_probe():
    probe = screen_probe("s23", 1080, 2340, 0.06)
    probe.tip.offset = TIP.tolist()
    return probe


def photo_touching(target_xyz, tilt=(0, 0, 0), camera=(10, -10, 520)):
    """The reference board, and the probe posed so its tip is at target_xyz."""
    centre = np.array([130.0, 60.0, 0.0])
    R, t = look_at(centre, camera[0], camera[1], camera[2])
    ref = Pose(R, t)
    R_probe_in_ref = rot(*tilt)
    probe_in_ref = Pose(R_probe_in_ref, target_xyz - R_probe_in_ref @ TIP)
    probe = ref.compose(probe_in_ref)
    board = calibrated_probe().board
    return render([(REF, ref.R, ref.t), (board, probe.R, probe.t)], px_per_mm=10)


def session(frames=5):
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    return DigitizeSession(calib, REF, calibrated_probe(), SCENE.target_points(), frames_per_point=frames)


def test_touch_layout_targets():
    pts = SCENE.target_points()
    assert len(pts) == 8 and all(p[2] == 0 for p in pts.values())
    ref = SCENE.board("reference")
    x, y = SCENE.targets["T1"]
    assert np.allclose(pts["T1"][:2], (np.array([x, y]) - ref.origin_px) * SCENE.pitch_mm)


def test_point_on_target_is_captured_and_matched():
    target = SCENE.target_points()["T1"]
    img = photo_touching(target, tilt=(10, -15, 5))
    s = session(frames=5)
    states = [s.update("f", img).state for _ in range(7)]
    assert states[:4] == ["moving", "holding", "holding", "holding"]
    assert states[4] == "captured"
    assert states[5:] == ["move", "move"]  # no second capture without moving away
    p = s.points[0]
    assert p.name == "T1"
    assert np.linalg.norm(p.error) < 1.0, p.error
    assert len(s.samples) == 7 and sum(1 for n, _ in s.samples if n == 1) == 5
    summary = s.summary()
    assert summary["matched"] == 1 and summary["xy_rms"] < 1.0


def test_moving_to_another_target_rearms():
    pts = SCENE.target_points()
    s = session(frames=4)
    for name in ("T1", "T5", "T8"):
        img = photo_touching(pts[name], tilt=(0, 10, 0))
        for _ in range(6):
            s.update("f", img)
    assert [p.name for p in s.points] == ["T1", "T5", "T8"]
    assert s.summary()["rms_3d"] < 1.5


def test_missing_probe_and_uncalibrated_tip():
    s = session()
    centre = np.array([130.0, 60.0, 0.0])
    R, t = look_at(centre, 10, -10, 520)
    step = s.update("f", render([(REF, R, t)], px_per_mm=10))
    assert step.state == "none" and step.reason == "probe not found"
    with pytest.raises(ValueError):
        DigitizeSession(CameraCalibration(SIZE, K.copy(), np.zeros(5)), REF, screen_probe("x", 1080, 2340, 0.06))


def test_undo_drops_the_last_point_and_rearms():
    pts = SCENE.target_points()
    s = session(frames=4)
    img = photo_touching(pts["T1"])
    for _ in range(5):
        s.update("f", img)
    assert len(s.points) == 1
    dropped = s.undo()
    assert dropped.name == "T1" and s.points == []
    assert all(n == 0 for n, _ in s.samples)  # frames kept, untagged
    states = [s.update("f", img).state for _ in range(4)]
    assert states[-1] == "captured"  # re-armed without moving away
    assert s.undo() is not None and s.undo() is None


def test_wand_fit_limit_is_looser_than_the_boards_and_nan_never_passes():
    target = SCENE.target_points()["T1"]
    img = photo_touching(target)
    s = session(frames=5)
    real = s.tracker.pose
    for rms, ok in ((1.5, True), (2.5, False), (float("nan"), False)):
        def pose(det, calib, min_points, rms=rms):
            p = real(det, calib, min_points)
            return Pose(p.R, p.t, rms, p.corners)
        s.tracker.pose = pose
        sample, why = s.locate("f", img)
        assert (sample is not None) == ok, (rms, why)
        if not ok:
            assert why.startswith("wand fit")


def test_auto_capture_off_only_tracks_until_capture_now():
    target = SCENE.target_points()["T1"]
    img = photo_touching(target)
    s = session(frames=5)
    s.auto_capture = False
    assert {s.update("f", img).state for _ in range(8)} == {"tracking"} and not s.points
    p = s.capture_now()
    assert p is not None and len(p.samples) == 5 and np.linalg.norm(p.error) < 1.0


def test_pose_smoother_steadies_and_follows_real_moves():
    from spt.pose import PoseSmoother

    rng = np.random.default_rng(1)
    sm = PoseSmoother(8)
    R = rot(10, 20, 30)
    raw, out = [], []
    for _ in range(40):
        t = np.array([0.0, 0.0, 600.0]) + rng.normal(0, 1.0, 3)
        raw.append(t)
        out.append(sm.update(Pose(rot(*rng.normal(0, 0.2, 3)) @ R, t)).t)
    assert np.std(np.array(out[10:]), axis=0).max() < np.std(np.array(raw[10:]), axis=0).max() / 2
    moved = sm.update(Pose(R, np.array([100.0, 0.0, 600.0])))  # a real move: no averaging across it
    assert moved.t[0] == pytest.approx(100.0)
    assert sm.update(None) is None and sm.poses == []


def photo_wand_only(target_xyz, camera=(10, -10, 520)):
    """The same view as photo_touching with the reference board covered."""
    centre = np.array([130.0, 60.0, 0.0])
    R, t = look_at(centre, camera[0], camera[1], camera[2])
    probe = Pose(R, t).compose(Pose(np.eye(3), target_xyz - TIP))
    board = calibrated_probe().board
    return render([(board, probe.R, probe.t)], px_per_mm=10)


def test_a_short_gap_is_filled_in_and_a_long_one_starts_again():
    target = SCENE.target_points()["T1"]
    seen, covered = photo_touching(target), photo_wand_only(target)
    s = session(frames=20)
    s.auto_capture = False
    t = 0.0
    for _ in range(3):
        t += 0.04
        s.update("f", seen, t)
    for _ in range(4):  # 0.16 s without the board: a flicker
        t += 0.04
        assert s.update("f", covered, t).state == "gap"
    t += 0.04
    assert s.update("f", seen, t).state == "tracking"
    assert s.filled_frames == 4 and len(s._window) == 8
    filled = [x for x in s._window if x.filled]
    assert len(filled) == 4 and all(np.linalg.norm(x.tip - target) < 1.0 for x in filled)
    for _ in range(20):  # 0.8 s without it: not a flicker; the frames start again
        t += 0.04
        s.update("f", covered, t)
    assert s.update("f", covered, t + 0.04).state == "none" and len(s._window) == 0
    t += 1.0
    s.update("f", seen, t)
    assert len(s._window) == 1 and s.filled_frames == 4


def test_interpolated_pose_and_a_held_pose():
    from spt.pose import PoseSmoother, interpolate_pose, turn_deg

    a = Pose(rot(0, 0, 0), np.array([0.0, 0.0, 500.0]))
    b = Pose(rot(0, 0, 40), np.array([100.0, 0.0, 500.0]))
    m = interpolate_pose(a, b, 0.25)
    assert m.t[0] == pytest.approx(25.0) and turn_deg(a, m) == pytest.approx(10.0, abs=1e-6)
    sm = PoseSmoother(4, hold_s=0.5)
    sm.update(a, now=0.0)
    held = sm.update(None, now=0.3)
    assert held is not None and sm.held and held.t[2] == pytest.approx(500.0)
    assert sm.update(None, now=0.6) is None and not sm.held  # gone longer than a flicker


def test_points_are_drawn_bigger_when_nearer():
    from spt.digitize import CAMERA, draw_points, point_radius_px

    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    assert point_radius_px(calib, 250.0) == pytest.approx(2 * point_radius_px(calib, 500.0))

    def area(z):
        img = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
        draw_points(img, calib, CAMERA, [("p", np.array([0.0, 0.0, z]), False)])
        return int(np.count_nonzero(img[..., 0] > 200))  # the cyan ball

    assert area(300.0) > 3 * area(600.0) > 0  # area goes with 1 / distance squared


def test_point_style_fixed_size_and_limits():
    from spt.digitize import CAMERA, draw_points

    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))

    def area(z, **style):
        img = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
        draw_points(img, calib, CAMERA, [("p", np.array([0.0, 0.0, z]), False)], style={"labels": False, **style})
        return int(np.count_nonzero(img[..., 0] > 200))

    assert area(300.0, size_mode="fixed", fixed_px=10) == area(900.0, size_mode="fixed", fixed_px=10)
    assert area(300.0, size_mode="fixed", fixed_px=20) > 3 * area(300.0, size_mode="fixed", fixed_px=10)
    near, capped = area(200.0), area(200.0, max_px=5)  # 4 mm at 200 mm: ~28 px, capped at 5
    assert capped < near / 10 and area(5000.0, min_px=8) > area(5000.0) * 3  # far: kept at 8 px


def test_draw_points_says_where_each_point_is_for_clicking():
    from spt.digitize import CAMERA, draw_points

    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    img = np.zeros((SIZE[1] // 2, SIZE[0] // 2, 3), np.uint8)
    pts = [("far", np.array([0.0, 0.0, 900.0]), False), ("near", np.array([20.0, 0.0, 300.0]), False),
           ("behind", np.array([0.0, 0.0, -100.0]), False)]
    drawn = draw_points(img, calib, CAMERA, pts, scale=0.5)
    assert [d[0] for d in drawn] == ["far", "near"]  # nearest last (drawn on top); none behind the camera
    name, x, y, r = drawn[1]
    assert x == pytest.approx(0.5 * (K[0, 2] + K[0, 0] * 20 / 300), abs=1) and y == pytest.approx(0.5 * K[1, 2], abs=1)
    assert r > drawn[0][3] and img[round(y), round(x), 0] > 200  # the ball is there
