"""Map probes (printed prism + marker map): probe files, tracking, pivot and digitize."""

import json

import cv2
import numpy as np
import pytest

from spt.calibration import CameraCalibration
from spt.detect import Detection, Observed
from spt.digitize import DigitizeSession
from spt.display import make_scene
from spt.markermap import MarkerDetector, MarkerMap
from spt.pivot import solve_pivot_robust
from spt.pose import Pose
from spt.prism import SMALL
from spt.probe import MapProbe, ProbeSpec, ProbeTracker, load_probe, screen_probe

from synth import K, SIZE, look_at, rot

CALIB = CameraCalibration(SIZE, K.copy(), np.zeros(5))
TIP = np.array([0.4, -0.3, -95.0])  # ball centre on the prism axis, a bit off nominal (80 mm)
SCENE = make_scene(1920, 1080, 0.153, "touch")
REF = SCENE.board("reference").spec


def glued_map(seed=1):
    """The hex30 as built: every marker a little off the design."""
    rng = np.random.default_rng(seed)
    m = MarkerMap.from_prism(SMALL)
    for e in m.elements.values():
        c = e.points().mean(0)
        dR = cv2.Rodrigues(rng.normal(size=3) * np.radians(1.0))[0]
        e.R, e.t = dR @ e.R, dR @ (e.t - c) + c + rng.uniform(-0.5, 0.5, 3)
    return m


def project_markers(mmap, pose, noise=0.0, rng=None):
    """Marker corners of the map seen from a camera with the map at `pose` (map -> camera)."""
    out = {}
    for k, e in mmap.elements.items():
        pts = e.points() @ pose.R.T + pose.t
        normal = pose.R @ e.R[:, 2]
        to_cam = -pts.mean(0)
        if normal @ to_cam / np.linalg.norm(to_cam) < 0.3:
            continue
        px, _ = cv2.projectPoints(pts, np.zeros(3), np.zeros(3), K, None)
        px = px.reshape(4, 2)
        if rng is not None:
            px = px + rng.normal(0, noise, (4, 2))
        out[int(k[1:])] = px
    return out


def project_board(spec, pose):
    n = (spec.squares_x - 1) * (spec.squares_y - 1)
    obj = np.array([spec.corner_xyz(i) for i in range(n)], float)
    px, _ = cv2.projectPoints(obj @ pose.R.T + pose.t, np.zeros(3), np.zeros(3), K, None)
    return Detection(px.reshape(-1, 2).astype(np.float32), np.arange(n, dtype=np.int32))


def probe_pose_with_tip_at(point_cam, R):
    """Probe -> camera pose that puts the tip at `point_cam`, orientation R."""
    return Pose(R, point_cam - R @ TIP)


def side_view(rx=0.0, ry=0.0, rz=0.0):
    """Probe axis roughly across the view, so several faces face the camera."""
    return rot(90 + rx, ry, rz)


# -- files -----------------------------------------------------------------------
def test_map_file_is_a_probe_and_keeps_its_tip(tmp_path):
    path = tmp_path / "hex30.map.json"
    MarkerMap.from_prism(SMALL).save(path)
    probe = load_probe(path)
    assert isinstance(probe, MapProbe)
    assert probe.tip.offset is None and probe.tip.guess == [0.0, 0.0, -80.0]  # design tip as the guess
    assert probe.phone_boards == [] and probe.marker_ids == set(SMALL.ids)

    probe.tip.kind, probe.tip.radius_mm, probe.tip.offset = "ball", 5.0, TIP.tolist()
    probe.save(path)
    again = load_probe(path)
    assert again.tip.kind == "ball" and again.tip.radius_mm == 5.0 and again.tip.offset == TIP.tolist()
    assert set(again.map.elements) == set(probe.map.elements)
    assert json.loads(path.read_text())["extras"]["nominal_tip"] == [0.0, 0.0, -80.0]  # map extras kept


def test_board_probe_files_still_load(tmp_path):
    path = tmp_path / "s23.probe.json"
    screen_probe("s23", 1080, 2340, 0.06).save(path)
    probe = load_probe(path)
    assert isinstance(probe, ProbeSpec) and probe.phone_boards == [probe.board]


# -- tracking --------------------------------------------------------------------
def test_tracker_finds_the_map_probe_in_phone_detections():
    true_map = glued_map()
    probe = MapProbe.from_map(true_map.copy())
    pose = probe_pose_with_tip_at(np.array([20.0, 10.0, 450.0]), side_view(10, 5, 20))
    markers = project_markers(true_map, pose)
    markers[5] = np.zeros((4, 2))  # a marker that is not the probe's: ignored
    tracker = ProbeTracker(probe)
    det = tracker.detect(Observed({}, SIZE, markers))
    assert set(det) <= probe.marker_ids and len(det) >= 4
    found = tracker.pose(det, CALIB)
    assert np.allclose(found.R, pose.R, atol=1e-6) and np.allclose(found.t, pose.t, atol=1e-4)
    assert len(tracker.pixels(det)) == 4 * len(det)
    assert set(tracker.raw(det)["markers"]) == {str(i) for i in det}


def test_tracker_needs_enough_marker_corners():
    probe = MapProbe.from_map(MarkerMap.from_prism(SMALL))
    tracker = ProbeTracker(probe)
    one = {60: np.array([[700.0, 500], [760, 500], [760, 560], [700, 560]])}
    assert tracker.pose(one, CALIB) is None  # 4 corners < 8
    assert tracker.detect(Observed({}, SIZE, {})) is None


def test_marker_detector_reads_phone_detections():
    c = np.arange(8, dtype=np.float32).reshape(4, 2)
    found = MarkerDetector().detect(Observed({}, SIZE, {61: c}))
    assert list(found) == [61] and found[61].dtype == np.float64


# -- pivot -----------------------------------------------------------------------
def test_pivot_with_a_map_probe_finds_the_ball_centre():
    """Rotate the glued probe about its ball centre: the measured map gives the tip
    to well under a millimetre; the design layout would be millimetres off."""
    rng = np.random.default_rng(3)
    true_map = glued_map()
    pivot = np.array([0.0, 30.0, 420.0])
    measured = ProbeTracker(MapProbe.from_map(true_map.copy()))
    nominal = ProbeTracker(MapProbe.from_map(MarkerMap.from_prism(SMALL)))
    got = {"measured": [], "nominal": []}
    for rx in (-20, 0, 20):
        for ry in (-20, 0, 20):
            for rz in (0, 60, 120):
                pose = probe_pose_with_tip_at(pivot, side_view(rx, ry, rz))
                markers = project_markers(true_map, pose, noise=0.15, rng=rng)
                for key, tracker in (("measured", measured), ("nominal", nominal)):
                    p = tracker.pose(tracker.detect(Observed({}, SIZE, markers)), CALIB)
                    assert p is not None
                    got[key].append(p)
    r, keep = solve_pivot_robust(got["measured"])
    assert np.linalg.norm(r.tip - TIP) < 0.3, r.tip
    assert np.linalg.norm(r.pivot - pivot) < 0.3
    assert r.rms_mm < 0.3
    r_nom, _ = solve_pivot_robust(got["nominal"])
    assert r_nom.rms_mm > 2 * r.rms_mm  # the glue errors show up as residual


# -- digitize --------------------------------------------------------------------
def test_digitize_with_a_map_probe_and_ball_tip():
    """Ball centre one radius in front of a touch target: captured, matched, and the
    target error is measured from the expected ball centre."""
    true_map = glued_map()
    probe = MapProbe.from_map(true_map.copy())
    probe.tip.kind, probe.tip.radius_mm, probe.tip.offset = "ball", 5.0, TIP.tolist()
    targets = SCENE.target_points()
    session = DigitizeSession(CALIB, REF, probe, targets, frames_per_point=4)

    centre = np.array([130.0, 60.0, 0.0])
    R, t = look_at(centre, 10, -10, 520)
    ref = Pose(R, t)
    name, target = next(iter(targets.items()))
    ball_ref = target + np.array([0.0, 0.0, -5.0])  # in front of the screen: towards the camera
    probe_in_ref = Pose(side_view(-60, 0, 30) , np.zeros(3))
    probe_in_ref.t = ball_ref - probe_in_ref.R @ TIP
    probe_cam = ref.compose(probe_in_ref)
    obs = Observed({REF.name: project_board(REF, ref)}, SIZE, project_markers(true_map, probe_cam))
    assert len(obs.markers) >= 2

    step = None
    for i in range(4):
        step = session.update(f"f{i}", obs)
    assert step.state == "captured", step.reason
    p = step.point
    assert p.target == name
    assert np.linalg.norm(p.xyz - ball_ref) < 0.05
    assert np.linalg.norm(p.error) < 0.05  # vs the expected centre, not the surface point
    assert np.allclose(session.targets[name], target)  # the targets themselves are unchanged
