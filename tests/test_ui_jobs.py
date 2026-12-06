"""The UI's Map probe and Digitize jobs, fed synthetic frames directly (as the camera
hub's reader threads would)."""

from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from synth import K, SIZE
from test_digitize import SCENE, calibrated_probe, photo_touching
from test_markermap import CALIB, aligned_to, look_from, perturbed
from test_probemap import markers_seen

from spt import paths
from spt.calibration import CameraCalibration
from spt.markermap import MarkerMap
from spt.prism import SMALL
from spt.probe import load_probe
from spt.ui.jobs import JOBS, DigitizeJob, MapProbeJob, PivotJob


class FakeHub:
    def __init__(self, sources):
        self.sources = {s.key: s for s in sources}
        self.lines, self.beeps = [], []
        self.project = None

    def log(self, text):
        self.lines.append(text)

    def beep(self, freq, ms):
        self.beeps.append(freq)


def source(key, calib):
    return SimpleNamespace(key=key, label=f"Fake {key}", calib=calib, calib_path=f"{key}.calib.json", phone=False)


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PROBES", tmp_path / "probes")
    monkeypatch.setattr(paths, "MEASUREMENTS", tmp_path / "measurements")
    monkeypatch.setattr(paths, "SCENES", tmp_path / "scenes")
    monkeypatch.setattr(paths, "REFERENCE_MAPS", tmp_path / "reference_maps")
    (tmp_path / "probes").mkdir()
    (tmp_path / "scenes").mkdir()
    return tmp_path


def test_all_jobs_listed_with_their_fields(out):
    assert set(JOBS) == {"preview", "pivot", "map-probe", "map-reference", "digitize", "calibrate", "measure",
                         "calibrate-screen"}
    assert [f["name"] for f in MapProbeJob.fields()][0] == "camera"
    assert [a["name"] for a in DigitizeJob.actions] == ["add", "undo"]


def test_pivot_tip_choice_says_what_the_file_has(out):
    probe = calibrated_probe()
    probe.tip.kind, probe.tip.radius_mm = "ball", 5.0
    probe.save(out / "probes" / "s23.probe.json")
    tip = PivotJob.fields()[1]
    assert tip["choices_by"]["field"] == "probe"
    keep = tip["choices_by"]["choices"][str(out / "probes" / "s23.probe.json")][0]
    assert keep == ["keep", "as in the file (ball, radius 5 mm)"]


def test_map_probe_job_collects_views_and_builds_the_map(out):
    rng = np.random.default_rng(5)
    nominal = MarkerMap.from_prism(SMALL)
    truth = aligned_to(perturbed(nominal, rng), nominal)
    hub = FakeHub([source("plain", None), source("cam", CALIB)])
    job = MapProbeJob({"design": SMALL.name, "views": 30})
    job.start(hub)
    assert job.src.key == "cam"  # the first calibrated camera
    cam_src = hub.sources["cam"]
    with pytest.raises(ValueError, match="only 0 views"):
        job.finish(save=True)
    for i in range(36):
        az, el = np.radians(10 * i), np.radians(20 * np.sin(i))
        cam = 300 * np.array([np.cos(el) * np.cos(az), np.cos(el) * np.sin(az), np.sin(el)])
        R, t = look_from(cam)
        for n in range(8):
            job.process(cam_src, i * 8 + n, SimpleNamespace(markers=markers_seen(truth, R, t, cam, rng)))
        job.process(hub.sources["plain"], 0, None)  # other cameras are ignored
    st = job.state()
    assert st["done"] and st["numbers"]["faces needing views"] == "none"
    assert 1400 in hub.beeps
    view = np.zeros((540, 960, 3), np.uint8)
    job.draw(cam_src, view, 0.5)
    assert view.any()
    lines = job.finish(save=True)
    assert lines[0].startswith(f"Marker map for {SMALL.name}")
    assert (out / "probes" / f"{SMALL.name}.map.json").exists()


def test_map_probe_job_needs_a_calibrated_camera(out):
    with pytest.raises(ValueError, match="calibrated camera"):
        MapProbeJob({"design": SMALL.name}).start(FakeHub([source("plain", None)]))
    with pytest.raises(ValueError, match="not an open calibrated"):
        MapProbeJob({"design": SMALL.name, "camera": "plain"}).start(FakeHub([source("plain", None), source("cam", CALIB)]))


def test_digitize_job_captures_saves_as_it_goes_and_undoes(out):
    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    scene_file = out / "scenes" / "scene_touch.json"
    SCENE.save(scene_file)
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    hub = FakeHub([source("cam", calib)])
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "scene": str(scene_file), "frames": 5})
    job.start(hub)
    src = hub.sources["cam"]
    name, target = next(iter(SCENE.target_points().items()))
    img = photo_touching(target)
    for n in range(8):
        job.process(src, n, img)
    st = job.state()
    assert name in st["numbers"] and [a["name"] for a in st["actions"]] == ["add", "auto", "undo", "learn"]
    assert any(line.startswith("captured") for line in hub.lines)
    rows = job.points_csv.read_text().splitlines()
    assert len(rows) == 2  # header + the point, written as it was captured

    assert job.action("undo") == [f"undo: removed {name}"]
    assert len(job.points_csv.read_text().splitlines()) == 1
    assert job.action("undo") == ["no point to undo"]
    with pytest.raises(ValueError):
        job.action("nope")
    lines = job.finish(save=True)
    assert lines[0].startswith("Digitized 0 points")


def test_digitize_job_needs_a_pivoted_probe(out):
    probe = calibrated_probe()
    probe.tip.offset = None
    probe.save(out / "probes" / "raw.probe.json")
    assert "not pivoted yet" in DigitizeJob.fields()[1]["choices"][0][1]
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    with pytest.raises(ValueError, match="pivot first"):
        DigitizeJob({"probe": str(out / "probes" / "raw.probe.json")}).start(FakeHub([source("cam", calib)]))
    assert load_probe(out / "probes" / "raw.probe.json").tip.offset is None


# -- Calibrate camera ----------------------------------------------------------------------

class Clock:
    """perf_counter stand-in: 1/30 s per call, so held views count as captured."""
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 1 / 30
        return self.t


@pytest.fixture(scope="module")
def calib_photos():
    from test_pipeline import calibration_photos
    return [img for _, img in calibration_photos()]


def test_calibrate_job_captures_saves_and_hands_over(out, calib_photos, monkeypatch):
    from spt.ui import jobs as jobs_mod
    from spt.ui.jobs import CalibrateJob

    monkeypatch.setattr(paths, "CALIBRATIONS", out / "calibrations")
    monkeypatch.chdir(out)  # raw frames go to captures/ under the working folder
    monkeypatch.setattr(jobs_mod.time, "perf_counter", Clock())
    old = out / "calibrations" / "fake_cam.calib.json"
    old.parent.mkdir()
    CameraCalibration(SIZE, K.copy(), np.zeros(5)).save(old)
    src = source("cam", None)
    src.label = "Fake Cam"
    src.live = SimpleNamespace(name="1", fourcc="MJPG")
    hub = FakeHub([src])
    job = CalibrateJob({"min_views": 10, "coverage": 0.7})
    job.start(hub)
    assert job.out == old
    for img in calib_photos:
        for n in range(20):  # hold each view still
            job.process(src, n, img)
    st = job.state()
    assert st["done"] and st["numbers"]["views"] == "12 / 10"
    view = np.zeros((300, 400, 3), np.uint8)
    job.draw(src, view, 0.25)
    assert view.any()
    lines = job.finish(save=True)
    assert any("moved to" in line for line in lines)
    assert len(list((out / "calibrations" / "old").glob("fake_cam_*.calib.json"))) == 1
    new = CameraCalibration.load(old)
    assert abs(new.camera_matrix[0, 0] - K[0, 0]) / K[0, 0] < 0.01
    assert new.camera["name"] == "Fake Cam"
    assert src.calib is not None and src.calib_path == str(old)  # the open camera uses it now
    assert len(list((out / "captures" / "calib_live").glob("fake_cam_*/view*.png"))) == 12


def test_calibrate_job_phone_focuses_on_the_board_first(out, calib_photos, monkeypatch):
    from spt.boards import REFERENCE
    from spt.detect import BoardDetector, Observed
    from spt.ui import jobs as jobs_mod
    from spt.ui.jobs import CalibrateJob

    calls = []
    link = SimpleNamespace(unlock_focus=lambda: calls.append("unlock"), lock_focus=lambda: calls.append("lock"),
                           set_detector=lambda **kw: calls.append(("detector", kw.get("max_fps"))),
                           set_focus=lambda lens, d: calls.append(("focus", d)))
    live = SimpleNamespace(name="phone:5", fourcc="phone", link=link, focus_d=2.5, focus_locked=False,
                           max_fps=10.0, lens="5", role="main", zoom=1.0)
    old_calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    old_calib.camera = {"name": "phone:5", "focus_d": 2.77}
    src = SimpleNamespace(key="phone:5", label="phone main", calib=old_calib, calib_path="phone_5.calib.json",
                          phone=True, live=live)
    hub = FakeHub([src])
    clock = [0.0]
    monkeypatch.setattr(jobs_mod.time, "monotonic", lambda: clock[0])
    job = CalibrateJob({})
    job.start(hub)
    assert calls[:2] == [("detector", 15.0), "unlock"]
    det = BoardDetector(REFERENCE).detect(calib_photos[0])
    seen = Observed({"reference": det}, SIZE, {})
    for t in (0.0, 1.0, 2.1):  # board steadily in view for 2 s -> lock
        clock[0] = t
        job.process(src, 1, seen)
    assert "lock" in calls and job.state()["numbers"]["focus"] == "locking"
    live.focus_locked = True
    job.process(src, 2, seen)
    assert job.phase == "capture" and any("focus locked" in line for line in hub.lines)
    assert job.finish(save=False) == ["cancelled, nothing saved"]
    assert calls[-2:] == [("detector", 10.0), ("focus", 2.77)]  # back to its calibration's focus


# -- Measure -------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def measure_photos():
    from test_live_measure import photo
    return [photo(15, 0, 420), photo(-15, 10, 450)]


def _measure_job(out, sources, **options):
    from test_live_measure import SCENE as MEASURE_SCENE

    from spt.ui.jobs import MeasureJob
    scene_file = out / "scenes" / "scene_measure.json"
    MEASURE_SCENE.save(scene_file)
    assert MeasureJob.fields()[0]["default"] == ""  # automatic: the screen's, else the last measure scene
    hub = FakeHub(sources)
    job = MeasureJob(options)
    job.start(hub)
    return job, hub


def test_measure_job_one_camera_captures_and_saves(out, measure_photos):
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    src = source("cam", calib)
    src.size = SIZE
    job, hub = _measure_job(out, [src], frames=5)
    assert job.session.frames_per_capture == 5
    for img in measure_photos:
        for n in range(8):
            job.process(src, n, img)
    st = job.state()
    assert st["numbers"]["captures"].startswith("2,")
    assert sum(line.startswith("capture ") for line in hub.lines) == 2
    view = np.zeros((300, 400, 3), np.uint8)
    job.draw(src, view, 0.25)
    assert view.any()
    lines = job.finish(save=True)
    assert lines[0].startswith("Live measurement vs exact truth")
    assert job.csv_path.parent.name == "measure_live" and job.csv_path.exists()


def test_measure_job_fuses_several_cameras_frame_groups(out, measure_photos):
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    a, b = source("a", calib), source("b", calib)
    a.size = b.size = SIZE
    job, hub = _measure_job(out, [a, b, source("plain", None)])
    assert job.keys == ["a", "b"] and job.session.frames_per_capture == 8
    job.process(a, 1, measure_photos[0])
    job.process(a, 2, measure_photos[0])
    assert job.groups == 0  # waits for b's next frame
    assert job.state()["hint"].startswith("waiting for Fake b")
    for img in measure_photos:
        for n in range(11):
            job.process(a, n, img)
            job.process(b, n, img)
    assert job.groups >= 22 and len(job.session.captures) == 2
    st = job.state()
    assert "Fake a" in st["numbers"] and "Fake b" in st["numbers"]
    lines = job.finish(save=True)
    assert any(line.startswith("Per camera") for line in lines)
    assert job.csv_path.parent.name == "measure_multi"


def test_measure_job_checks_the_camera_size(out):
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    src = source("cam", calib)
    src.size = (640, 480)
    with pytest.raises(ValueError, match="its calibration is for"):
        _measure_job(out, [src])


def test_digitize_job_captures_into_the_open_project(out):
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    hub = FakeHub([source("cam", calib)])
    project = Project.create("part", out / "projects")
    project.import_csv("name,group\nfl_upper,front left\nfl_lower,front left\n")
    hub.project = project
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "frames": 5})
    job.start(hub)
    assert job.points_csv.parent == project.folder
    assert job.state()["hint"] == "touch fl_upper and hold still"
    _, target = next(iter(SCENE.target_points().items()))
    img = photo_touching(target)
    for n in range(8):
        job.process(hub.sources["cam"], n, img)
    cap = project.point("fl_upper").captures[0]
    assert cap.probe == "s23.probe.json" and cap.camera == "Fake cam" and cap.session == job.points_csv.name
    assert project.current == "fl_lower" and job.state()["numbers"]["next point"] == "fl_lower"
    assert "fl_upper" in job.points_csv.read_text()  # the session log names it too
    job.action("undo")
    assert project.point("fl_upper").captures == [] and project.current == "fl_upper"
    assert Project.load(project.folder).point("fl_upper").captures == []


def test_digitize_job_makes_a_new_point_when_none_is_waiting(out):
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("empty", out / "projects")
    hub.project = project
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "frames": 5})
    job.start(hub)
    assert job.state()["hint"] == "touch a new point and hold still (it becomes P1)"
    _, target = next(iter(SCENE.target_points().items()))
    img = photo_touching(target)
    for n in range(8):
        job.process(hub.sources["cam"], n, img)
    assert [p.name for p in project.points] == ["P1"] and len(project.point("P1").captures) == 1
    assert project.current is None and "P1" in job.points_csv.read_text()


def test_markers_are_outlined_with_their_ids():
    import cv2

    from spt.detect import Detection
    from spt.probe import draw_detection

    view = np.zeros((480, 960, 3), np.uint8)
    square = np.array([[100, 100], [200, 100], [200, 200], [100, 200]], float)
    draw_detection(view, {7: square}, (0, 255, 0), scale=1.0)
    assert view[100, 150].any() and view[150, 100].any()  # the outline
    assert view[150:160, 140:160].any()  # the ID in the middle
    assert not view[300:, 300:].any()
    view[:] = 0
    det = Detection(np.array([[300.0, 300.0]]).reshape(-1, 1, 2), np.array([[1]]))
    draw_detection(view, det, (0, 255, 0))
    assert view[300, 300].any() and cv2.countNonZero(view[:, :, 1]) < 200
    draw_detection(view, None, (0, 255, 0))


def test_digitize_overlay_shows_the_points_and_the_tip_with_their_eyes(out):
    from spt import digitize
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    hub = FakeHub([source("cam", calib)])
    hub.overlay = {"points": True, "tip": True}
    project = Project.create("overlay", out / "projects")
    hub.project = project
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "frames": 5})
    job.start(hub)
    _, target = next(iter(SCENE.target_points().items()))
    img = photo_touching(target)
    for n in range(8):
        job.process(hub.sources["cam"], n, img)
    assert project.point("P1").captures

    def colour_count(colour):
        view = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
        job.draw(hub.sources["cam"], view, 1.0)
        return int(np.all(view == colour, axis=2).sum()), view

    q = digitize._project(calib, job.session.last_ref, [project.point("P1").xyz])[0]
    n, view = colour_count(digitize.POINT_COLOR)
    assert n > 20 and np.all(view[round(q[1]) - 3: round(q[1]) + 4, round(q[0]) - 3: round(q[0]) + 4]
                             == digitize.POINT_COLOR, axis=2).any()  # drawn where it is in space
    assert colour_count(digitize.TIP_COLOR)[0] > 20  # the wand's tip
    # A line group joins its points on the view.
    project.add_point("L2")
    for axis, v in zip("xyz", project.point("P1").xyz + [40.0, 0.0, 0.0]):
        project.set_coordinate("L2", axis, float(v))
    project.set_group(["P1", "L2"], "edge")
    assert colour_count(digitize.LINE_COLOR)[0] == 0  # a plain group
    project.set_line("edge", "direct")
    assert colour_count(digitize.LINE_COLOR)[0] > 20
    project.remove_point("L2")
    assert colour_count(digitize.LINE_COLOR)[0] == 0
    project.set_hidden("P1", True)  # its eye
    assert colour_count(digitize.POINT_COLOR)[0] == 0
    project.set_hidden("P1", False)
    hub.overlay["points"] = False  # the eye for all points
    assert colour_count(digitize.POINT_COLOR)[0] == 0
    hub.overlay["tip"] = False  # the tip's eye
    assert colour_count(digitize.TIP_COLOR)[0] == 0
    # Without a project, the session's own points are drawn.
    view = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    digitize.draw(view, job.session, job.step)
    assert np.all(view == digitize.POINT_COLOR, axis=2).sum() > 20

    # Preview shows the project's points too, placed by the reference board, with the
    # square size the captures were measured with.
    from spt.boards import REFERENCE
    from spt.ui.jobs import PreviewJob

    assert project.reference_square_mm() == pytest.approx(REFERENCE.square_mm)
    hub.overlay = {"points": True, "tip": True}
    preview = PreviewJob()
    preview.start(hub)
    preview.process(hub.sources["cam"], 1, img)
    view = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    preview.draw(hub.sources["cam"], view, 1.0)
    assert np.all(view == digitize.POINT_COLOR, axis=2).sum() > 20
    hub.overlay["points"] = False
    view[:] = 0
    preview.draw(hub.sources["cam"], view, 1.0)
    assert np.all(view == digitize.POINT_COLOR, axis=2).sum() == 0


def test_digitize_shows_the_tip_without_the_reference_board(out):
    from synth import look_at, render

    from spt import digitize
    from spt.pose import Pose

    probe_file = out / "probes" / "s23.probe.json"
    probe = calibrated_probe()
    probe.save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "frames": 5})
    job.start(hub)
    R, t = look_at(np.zeros(3), 10, -10, 480)
    img = render([(probe.board, R, t)], px_per_mm=10)  # the wand only
    job.process(hub.sources["cam"], 1, img)
    assert "reference board isn't in view" in job.state()["hint"]
    tip_cam = Pose(R, t).apply(job.session.tip_offset)
    live = job.state()["numbers"]["tip, camera frame (not recorded)"]  # values without the board
    # One camera: depth (z) is its weakest direction (0.3 mm here at 490 mm).
    assert np.allclose([float(v) for v in live.split()[1::2]], tip_cam, atol=0.5)
    view = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    job.draw(hub.sources["cam"], view, 1.0)
    assert np.all(view == digitize.TIP_COLOR, axis=2).sum() > 20
    tip_px = digitize._project_cam(job.session.calib, [Pose(R, t).apply(job.session.tip_offset)])[0]
    near = view[round(tip_px[1]) - 6: round(tip_px[1]) + 7, round(tip_px[0]) - 6: round(tip_px[0]) + 7]
    assert np.all(near == digitize.TIP_COLOR, axis=2).any()  # drawn where the tip is


def test_digitize_can_measure_from_the_camera_without_the_board(out):
    from synth import look_at, render

    from spt import digitize
    from spt.pose import Pose
    from spt.project import Capture, Project
    from spt.ui.jobs import PreviewJob

    probe_file = out / "probes" / "s23.probe.json"
    probe = calibrated_probe()
    probe.save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    hub.overlay = {"points": True, "tip": True}
    project = Project.create("no board", out / "projects")
    hub.project = project
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "frames": 5, "measure_from": "camera"})
    job.start(hub)
    R, t = look_at(np.zeros(3), 10, -10, 480)
    img = render([(probe.board, R, t)], px_per_mm=10)  # the wand only, held still
    for n in range(8):
        job.process(hub.sources["cam"], n, img)
    cap = project.point("P1").captures[0]
    assert cap.frame == "camera: Fake cam" and cap.ref_square_mm is None
    assert np.allclose(cap.xyz, Pose(R, t).apply(job.session.tip_offset), atol=0.5)  # depth ~0.3 mm off
    assert job.state()["numbers"]["measured from"] == "the camera (keep it still)"
    assert project.frame_text() == "the camera Fake cam (it must not move)"
    # One base per project: a board-measured capture is refused, and so is starting
    # Digitize from the board on it.
    with pytest.raises(ValueError, match="measured from the camera Fake cam"):
        project.record("P1", Capture([0.0, 0.0, 0.0], 0.1, 5, "t", frame="reference"))
    with pytest.raises(ValueError, match="pick that in 'measure from'"):
        DigitizeJob({"auto_capture": "on", "probe": str(probe_file)}).start(hub)
    # Preview shows the points in that camera, no board needed.
    preview = PreviewJob()
    preview.start(hub)
    preview.process(hub.sources["cam"], 1, img)
    view = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    preview.draw(hub.sources["cam"], view, 1.0)
    assert np.all(view == digitize.POINT_COLOR, axis=2).sum() > 20


def test_add_point_here_records_where_the_tip_is_now(out):
    from synth import look_at, render

    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    probe = calibrated_probe()
    probe.save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("here", out / "projects")
    project.import_csv("name\nwaiting\n")  # a listed point waits: Add point still makes a new one
    hub.project = project
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "frames": 15})
    job.start(hub)
    _, target = next(iter(SCENE.target_points().items()))
    img = photo_touching(target)
    for n in range(3):  # seen, not held long enough to capture by itself
        job.process(hub.sources["cam"], n, img)
    assert project.point("waiting").captures == []
    lines = job.action("add")
    assert lines[0].startswith("captured P1") and len(project.point("P1").captures) == 1
    assert project.point("P1").captures[0].frames == 3 and project.point("waiting").captures == []
    R, t = look_at(np.zeros(3), 10, -10, 480)
    # Measuring from the camera, no board is needed.
    cam_project = Project.create("here cam", out / "projects")
    hub.project = cam_project
    cam_job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "measure_from": "camera"})
    cam_job.start(hub)
    cam_job.process(hub.sources["cam"], 11, render([(probe.board, R, t)], px_per_mm=10))
    cam_job.action("add")
    assert cam_project.point("P1").captures[0].frame == "camera: Fake cam"


def test_digitize_uses_the_board_screens_real_board_size(out, tmp_path):
    from spt.display import make_scene

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    scene_file = tmp_path / "scene_measure.json"
    scene = make_scene(1920, 1080, 0.153, "measure")
    scene.save(scene_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    hub.screen_state = lambda: {"layout": "measure", "scene": str(scene_file)}
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file)})  # automatic (also what older settings had)
    job.start(hub)
    real = scene.board("reference").spec.square_mm
    assert job.session.reference.square_mm == pytest.approx(real) and abs(real - 30.0) > 1
    printed = DigitizeJob({"auto_capture": "on", "probe": str(probe_file), "scene": "printed"})
    printed.start(hub)
    assert printed.session.reference.square_mm == pytest.approx(30.0)
    assert any("printed board's size is used" in line for line in hub.lines)
    hub.screen_state = lambda: None  # nothing shown: the printed board
    job = DigitizeJob({"auto_capture": "on", "probe": str(probe_file)})
    job.start(hub)
    assert job.session.reference.square_mm == pytest.approx(30.0)


def test_auto_capture_toggles_while_digitize_runs(out):
    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    job = DigitizeJob({"probe": str(probe_file), "frames": 5})  # auto-capture off by default
    job.start(hub)
    _, target = next(iter(SCENE.target_points().items()))
    img = photo_touching(target)
    for n in range(8):
        job.process(hub.sources["cam"], n, img)
    st = job.state()
    assert not job.session.points and "press Add point" in st["hint"]
    assert [a["label"] for a in st["actions"]][1] == "Auto-capture: off"
    job.action("auto")
    assert job.state()["actions"][1]["label"] == "Auto-capture: on"
    for n in range(8, 16):
        job.process(hub.sources["cam"], n, img)
    assert len(job.session.points) == 1
    assert "tip" in job.state()["numbers"] and job.ref_s is not None  # the steadied view


def test_calibrate_takes_the_board_screens_board_automatically(out, tmp_path):
    from spt.display import make_scene
    from spt.ui.jobs import CalibrateJob, board_scene

    scene_file = tmp_path / "scene_measure.json"
    make_scene(1920, 1080, 0.153, "measure").save(scene_file)
    hub = FakeHub([source("cam", None)])
    hub.screen_state = lambda: {"layout": "measure", "scene": str(scene_file)}
    assert board_scene(hub, "") == str(scene_file) and board_scene(hub, "printed") is None
    assert CalibrateJob.screen_layout == "calib" and CalibrateJob.fields()[1]["default"] == ""
    hub.screen_state = lambda: None
    assert board_scene(hub, "") is None


def _scene_with_and_without_board(target_xyz):
    """The same camera and wand, with the reference board in view and hidden."""
    from synth import look_at, render, rot
    from test_digitize import REF, TIP

    from spt.pose import Pose

    R, t = look_at(np.array([130.0, 60.0, 0.0]), 10, -10, 520)
    ref = Pose(R, t)
    probe_in_ref = Pose(rot(0, 0, 0), np.asarray(target_xyz, float) - TIP)
    probe = ref.compose(probe_in_ref)
    board = calibrated_probe().board
    return (render([(REF, ref.R, ref.t), (board, probe.R, probe.t)], px_per_mm=10),
            render([(board, probe.R, probe.t)], px_per_mm=10))


def _ticking(dt):
    """A frame clock: each call is dt seconds after the last."""
    t = [0.0]

    def clock():
        t[0] += dt
        return t[0]
    return clock


def test_a_flicker_keeps_the_frames_and_fills_the_gap_in(out):
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("flicker", out / "projects")
    hub.project = project
    job = DigitizeJob({"probe": str(probe_file), "scene": "printed", "frames": 15})
    job.clock = _ticking(0.04)  # 25 frames a second
    job.start(hub)
    _, target = next(iter(SCENE.target_points().items()))
    with_board, without = _scene_with_and_without_board(target)
    cam = hub.sources["cam"]
    for n in range(3):
        job.process(cam, n, with_board)
    for n in range(3, 6):  # the board missed for 3 frames (0.12 s)
        job.process(cam, n, without)
        assert job.in_gap and job.step.sample is not None  # the last step stays: no flicker in the hint
        assert job.ref_s is not None and job.smooth_ref.held  # the board stays on the view
    job.process(cam, 6, with_board)
    assert not job.in_gap and job.session.filled_frames == 3
    assert job.state()["numbers"]["frames kept across flickers"] == "3"
    assert "captured" in job.action("add")[0]
    cap = project.point("P1").capture
    assert cap.frames == 7  # 4 seen + 3 filled in: none lost
    assert np.allclose(cap.xyz, project.point("P1").xyz)
    rows = (project.folder / job.frames_csv.name).read_text().splitlines()
    assert rows[0].endswith(",board") and sum(r.endswith(",interpolated") for r in rows) == 3


def test_a_point_without_the_board_waits_and_joins_when_it_is_back(out):
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("waiting", out / "projects")
    hub.project = project
    job = DigitizeJob({"probe": str(probe_file), "scene": "printed"})
    job.clock = _ticking(0.1)  # 10 frames a second: 0.6 s without the board is more than a flicker
    job.start(hub)
    _, target = next(iter(SCENE.target_points().items()))
    with_board, without = _scene_with_and_without_board(target)
    for n in range(4):
        job.process(hub.sources["cam"], n, with_board)
    job.action("add")  # with the board: P1, the reference
    reference_xyz = project.point("P1").xyz
    for n in range(4, 10):  # the board is covered; the camera stays put
        job.process(hub.sources["cam"], n, without)
    st = job.state()
    assert [a["name"] for a in st["actions"]] == ["add", "auto", "undo", "learn"]
    assert "saved in camera coordinates" in job.action("add")[0]
    st = job.state()
    assert st["numbers"]["waiting for the board"] == "P2" and "don't move the camera" in st["hint"]
    join = next(a for a in st["actions"] if a["name"] == "join")
    assert join["disabled"] is True  # not until the board is back
    row = next(r for r in project.table() if r["name"] == "P2")
    assert row["xyz"] is None and row["waiting_xyz"] is not None  # camera coordinates, shown apart
    assert project.base_frame() == "reference"  # the waiting capture doesn't change it
    for n in range(10, 16):
        job.process(hub.sources["cam"], n, with_board)
    st = job.state()
    assert "camera check" in st["numbers"] and "board 0.0 mm" in st["numbers"]["camera check"]
    assert not next(a for a in st["actions"] if a["name"] == "join")["disabled"]
    assert "joined P2" in job.action("join")[0]
    cap = project.point("P2").capture
    assert cap.joined and not cap.pending and cap.frame == "reference"
    assert np.allclose(cap.xyz, reference_xyz, atol=1.0)  # where the board says the tip was
    assert project.table()[1]["confidence"]["level"] in ("medium", "low")  # joined: never high
    assert project.waiting_points() == []
    # Discard throws a waiting capture away.
    for n in range(16, 23):  # 0.7 s: gone, not a flicker
        job.process(hub.sources["cam"], n, without)
    job.action("add")
    assert job.action("discard")[0].startswith("discarded")
    assert project.point("P3").captures == [] and project.waiting_points() == []


def test_the_camera_check_sees_a_moved_picture(out):
    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    job = DigitizeJob({"probe": str(probe_file)})
    job.start(hub)
    rng = np.random.default_rng(3)
    img = cv2.GaussianBlur(rng.integers(0, 255, (SIZE[1], SIZE[0])).astype(np.uint8), (0, 0), 6)
    job.process(hub.sources["cam"], 1, img)
    job.wait_since = (job.small.copy(), None)
    job.process(hub.sources["cam"], 2, img)
    text, still = job.camera_check()
    assert still and "shifted 0.0 px" in text
    job.process(hub.sources["cam"], 3, np.roll(img, 30, axis=1))  # the camera turned a little
    text, still = job.camera_check()
    assert not still and abs(float(text.split("shifted ")[1].split(" px")[0]) - 30) < 3


def test_map_reference_job_maps_the_pieces_and_digitize_offers_the_map(out):
    from test_refmap import cameras, seen, truth

    from spt.ui.jobs import MapReferenceJob

    rng = np.random.default_rng(3)
    real = truth()
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    job = MapReferenceJob({"map_name": "bench / 1", "views": 10, "min_turn": 8})
    job.start(hub)
    job.observer.observe = lambda data, markers=None: (data, [])  # synthetic observations as the frames
    cam_src, n = hub.sources["cam"], 0
    for cam in cameras(rng):
        for _ in range(5):
            job.process(cam_src, n, seen(real, cam, rng))
            n += 1
        job.process(cam_src, n, {})
    st = job.state()
    assert st["numbers"]["mapped"].startswith("6: ") and st["numbers"]["seen, not mapped yet"] == "none"
    assert st["done"]
    lines = job.finish(True)
    path = out / "reference_maps" / "bench  1.refmap.json"  # unsafe characters dropped from the name
    assert path.exists() and any("wrote" in ln for ln in lines)
    choices = next(f for f in DigitizeJob.fields() if f["name"] == "scene")["choices"]
    assert [str(path), "reference map: bench  1"] in choices


def test_digitize_measures_from_a_reference_map_with_the_reference_board_out_of_view(out):
    from synth import look_at, render

    from spt.boards import REFERENCE, TARGET
    from spt.digitize import DigitizeSession
    from spt.pose import Pose
    from test_digitize import TIP

    mmap = MarkerMap("bench", extras={"kind": "reference"})
    mmap.add_board(REFERENCE)
    mmap.add_board(TARGET, R=np.eye(3), t=np.array([240.0, 0.0, 0.0]))  # beside it, measured by mapping
    R, t = look_at(np.array([230.0, 120.0, 0.0]), 10, -10, 650)
    ref = Pose(R, t)
    tgt = ref.compose(Pose(np.eye(3), np.array([240.0, 0.0, 0.0])))
    target_xyz = np.array([150.0, 110.0, 0.0])
    probe = ref.compose(Pose(np.eye(3), target_xyz - TIP))
    wand = calibrated_probe()
    img = render([(TARGET, tgt.R, tgt.t), (wand.board, probe.R, probe.t)], px_per_mm=10)  # no reference board
    s = DigitizeSession(CameraCalibration(SIZE, K.copy(), np.zeros(5)), REFERENCE, wand, {}, frames_per_point=5,
                        ref_map=mmap, auto_capture=False)
    for i in range(6):
        step = s.update("f", img, i * 0.04)
    assert step.state == "tracking", step.reason
    p = s.capture_now()
    assert np.linalg.norm(p.xyz - target_xyz) < 1.5  # in the reference board's frame
    # Without the map, the same picture has no reference board.
    plain = DigitizeSession(CameraCalibration(SIZE, K.copy(), np.zeros(5)), REFERENCE, wand, {}, frames_per_point=5)
    assert plain.update("f", img, 0.0).reason == "reference board not found"


def test_preview_places_points_with_the_reference_map_they_were_measured_with(out):
    from synth import look_at, render

    from spt.boards import REFERENCE, TARGET
    from spt.detect import BoardDetector
    from spt.pose import Pose
    from spt.project import Capture, Project
    from spt.ui.jobs import PreviewJob

    (out / "reference_maps").mkdir()
    mmap = MarkerMap("bench", extras={"kind": "reference"})
    mmap.add_board(REFERENCE)
    mmap.add_board(TARGET, R=np.eye(3), t=np.array([240.0, 0.0, 0.0]))
    mmap.save(out / "reference_maps" / "bench.refmap.json")
    project = Project.create("mapped", out / "projects")
    project.add_point("a")
    project.record("a", Capture([100.0, 50.0, 0.0], 0.1, 15, "2026-12-05 20:00:00", ref_square_mm=30.0,
                                ref_map="bench.refmap.json"))
    assert project.reference_map() == "bench.refmap.json"
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    hub.project, hub.overlay = project, {"points": True, "tip": True}
    job = PreviewJob()
    job.start(hub)
    R, t = look_at(np.array([230.0, 120.0, 0.0]), 10, -10, 650)
    ref = Pose(R, t)
    tgt = ref.compose(Pose(np.eye(3), np.array([240.0, 0.0, 0.0])))
    img = render([(TARGET, tgt.R, tgt.t)], px_per_mm=10)  # only the target board in view
    boards = {"target": BoardDetector(TARGET).detect(img)}
    pose = job._reference_pose(hub.sources["cam"], boards, {})
    # A small board alone, 240 mm from the origin: a few mm, mostly in depth (more pieces in view do better).
    assert pose is not None and np.linalg.norm(pose.t - ref.t) < 4.0


def test_digitize_learns_a_board_placed_while_measuring_and_measures_from_it(out):
    from synth import look_at, render

    from spt.boards import REFERENCE, TARGET
    from spt.pose import Pose
    from spt.project import Project
    from test_digitize import TIP

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("grow", out / "projects")
    hub.project = project
    job = DigitizeJob({"probe": str(probe_file), "scene": "printed", "frames": 5})
    job.clock = _ticking(0.04)
    job.start(hub)
    assert job.learner is not None
    R, t = look_at(np.array([230.0, 120.0, 0.0]), 10, -10, 650)
    ref = Pose(R, t)
    tgt = ref.compose(Pose(np.eye(3), np.array([240.0, 0.0, 0.0])))  # placed beside the reference board
    target_xyz = np.array([150.0, 110.0, 0.0])
    probe = ref.compose(Pose(np.eye(3), target_xyz - TIP))
    wand = calibrated_probe().board
    both = render([(REFERENCE, ref.R, ref.t), (TARGET, tgt.R, tgt.t), (wand, probe.R, probe.t)], px_per_mm=10)
    cam = hub.sources["cam"]
    n = 0
    for _ in range(12):  # the camera still, both boards in view
        job.process(cam, n, both)
        n += 1
    assert job.learned == ["b:target"] and "target board" in job.state()["numbers"]["reference pieces"]
    maps = list((out / "reference_maps").glob("*.refmap.json"))
    assert len(maps) == 1 and maps[0].name.startswith("grow ")
    # The reference board covered: the target board carries the reference now.
    only_target = render([(TARGET, tgt.R, tgt.t), (wand, probe.R, probe.t)], px_per_mm=10)
    for _ in range(6):
        job.process(cam, n, only_target)
        n += 1
    assert "captured" in job.action("add")[0]
    cap = project.point("P1").capture
    assert np.linalg.norm(np.array(cap.xyz) - target_xyz) < 1.5 and cap.ref_map == maps[0].name
    assert project.ref_map == maps[0].name  # the project remembers its reference
    pieces = job.reference_pieces()
    assert [x["name"] for x in pieces["pieces"]] == ["reference board", "target board"] and pieces["live"]
    before = maps[0].read_bytes()
    lines = job.finish(False)  # Stop: the map is left as learned
    assert any("kept as learned" in ln for ln in lines) and maps[0].read_bytes() == before
    lines = job.finish(True)
    assert any(ln.startswith("Reference map") for ln in lines)  # bundle-adjusted at Finish
    job.remove_piece("b:target")  # taken out while measuring: saved, and not learned again in place
    assert "b:target" not in MarkerMap.load(maps[0]).elements
    for _ in range(12):
        job.process(cam, n, both)
        n += 1
    assert "b:target" not in job.session.ref_map.elements


def test_digitize_learning_with_the_board_screen_takes_loose_markers_only(out):
    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    scene = out / "scenes" / "scene_touch.json"
    SCENE.save(scene)
    job = DigitizeJob({"probe": str(probe_file), "scene": str(scene)})
    job.start(hub)
    assert job.learner is not None and "b:target" not in job.learner.catalog.elements
    assert "m136" in job.learner.catalog.elements
    off = DigitizeJob({"probe": str(probe_file), "scene": str(scene), "learn": "off"})
    off.start(hub)
    assert off.learner is None and "learn" not in [a["name"] for a in off.state()["actions"]]


def test_markers_learned_on_the_board_screen_are_used_again_with_that_layout(out):
    from spt import refmap

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    scene = out / "scenes" / "scene_touch.json"
    SCENE.save(scene)
    square = SCENE.board("reference").spec.square_mm
    m = refmap.root_map(square, "Test 1")
    m.add_marker(136, 25.0, R=np.diag([1.0, -1.0, -1.0]), t=np.array([300.0, 40.0, 0.0]))
    m.extras.update({"root_source": "board screen", "root_layout": "touch", "root_square_mm": round(square, 4)})
    (out / "reference_maps").mkdir()
    path = out / "reference_maps" / "Test 1 20261205_210000.refmap.json"
    m.save(path)
    job = DigitizeJob({"probe": str(probe_file), "scene": str(scene)})
    job.start(hub)
    assert job.map_file == path and "m136" in job.session.ref_map.elements and job.ref_map_name == path.name
    assert refmap.printed_maps() == []  # automatic without the screen never takes it for the printed board
    # Grouped while running: the map file, the learner and what Digitize looks for follow.
    BLANK = np.zeros((SIZE[1], SIZE[0]), np.uint8)  # no boards in it; the markers are given
    m.add_marker(137, 25.0, R=np.diag([1.0, -1.0, -1.0]), t=np.array([340.0, 40.0, 0.0]))
    m.save(path)
    job = DigitizeJob({"probe": str(probe_file), "scene": str(scene)})
    job.start(hub)
    lines = job.edit_pieces("group", ["m136", "m137"])
    assert lines[0].startswith("grouped 136, 137") and "g:136+137" in refmap.MarkerMap.load(path).elements
    assert "g:136+137" in job.learner.catalog.elements
    corners = {136: np.zeros((4, 2)) + [100, 100], 137: np.zeros((4, 2)) + [200, 100]}
    obs, dets = job.session.ref_observer.observe(BLANK, corners)
    assert set(obs) == {"g:136+137"} and set(dets["g:136+137"]) == {136, 137}
    job.edit_pieces("remove", "m137")
    obs, _ = job.session.ref_observer.observe(BLANK, corners)
    assert set(obs) == {"g:136+137", "m137"}  # out of the group: seen alone (grey)
    job.edit_pieces("ungroup", "g:136+137")
    assert set(job.session.ref_observer.observe(BLANK, corners)[0]) == {"m136", "m137"}


class FakeScreen:
    """The board screen: what it shows, by the job's request."""

    def __init__(self):
        self.shown = {"monitor": 3, "layout": "measure", "pitch_mm": 0.153, "size_ok": True, "scene": "x"}
        self.images, self.layouts = 0, []

    def state(self):
        return self.shown

    def show_image(self, image, layout="screen calibration"):
        assert image.shape == (1080, 1920)
        self.images += 1
        self.shown = dict(self.shown, layout=layout, scene=None)

    def show(self, monitor, layout, pitch):
        self.layouts.append(layout)
        self.shown = dict(self.shown, layout=layout)


def test_calibrate_on_screen_drives_the_screen_and_saves(out, monkeypatch):
    from test_screencal import PLACES, placement, seen

    from spt import display
    from spt.detect import Observed
    from spt.ui.jobs import CalibrateScreenJob

    monkeypatch.setattr(paths, "CALIBRATIONS", out / "calibrations")
    monkeypatch.chdir(out)
    monkeypatch.setattr(display, "list_monitors",
                        lambda: [SimpleNamespace(index=3, width=1920, height=1080, name="Kamvas")])
    src = source("cam", None)
    src.label = "Fake Cam"
    src.live = SimpleNamespace(name="1", fourcc="MJPG")
    hub = FakeHub([src])
    with pytest.raises(ValueError, match="board screen first"):
        CalibrateScreenJob({}).start(hub)
    hub.board_screen = FakeScreen()
    job = CalibrateScreenJob({"min_placements": 3})
    job.clock = _ticking(1 / 30)
    job.start(hub)
    rng = np.random.default_rng(3)
    n = 0
    for p in PLACES[:4]:
        pose = placement(*p)
        for _ in range(900):
            want = job.cal.want if job.cal is not None else -1
            job.process(src, n, seen(job.cal, want, pose, rng) if job.cal is not None
                        else Observed({}, SIZE))
            n += 1
            if job.step.state == "placed":
                break
        assert job.step.state == "placed", job.step
    st = job.state()
    assert st["numbers"]["placements"] == "4 / 3" and "focal length" in st["numbers"]
    assert hub.board_screen.images > 4 * len(job.cal.steps)  # the static board and every step, each placement
    view = np.zeros((300, 400, 3), np.uint8)
    job.draw(src, view, 0.25)
    lines = job.finish(save=True)
    assert hub.board_screen.layouts == ["measure"]  # the screen back as it was
    new = CameraCalibration.load(out / "calibrations" / "fake_cam.calib.json")
    assert abs(new.camera_matrix[0, 0] - K[0, 0]) / K[0, 0] < 0.01 and any("placements" in ln for ln in lines)
    assert src.calib is not None and (job.obs_dir / "placements.json").exists()


def test_digitize_says_when_a_reference_piece_moved_and_can_change_the_origin(out):
    from spt import refmap
    from spt.ui.jobs import MOVED_FRAMES

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    m = refmap.root_map(30.0, "bench")
    for i, x in ((136, 300.0), (137, 340.0)):
        m.add_marker(i, 25.0, R=np.diag([1.0, -1.0, -1.0]), t=np.array([x, 40.0, 0.0]))
    (out / "reference_maps").mkdir()
    path = out / "reference_maps" / "bench.refmap.json"
    m.save(path)
    job = DigitizeJob({"probe": str(probe_file), "scene": str(path)})
    job.start(hub)
    s = job.session
    four = (np.arange(4), np.zeros((4, 2)))
    s.last_obs = {"b:reference": four, "m136": four, "m137": four}
    for i in range(MOVED_FRAMES):  # left out frame after frame: moved
        s.left_out, s.fit_report = ["m136"], {"moved_mm": {"m136": 12.0}}
        job._check_moved()
        assert (300 in hub.beeps) == (i == MOVED_FRAMES - 1)
    err = [ln for ln in hub.lines if "ERROR" in ln]
    assert len(err) == 1 and "136 (12 mm off)" in err[0] and "Remove it" in err[0]
    assert job.state()["numbers"]["MOVED"] == "136 (12 mm)"
    job._check_moved()  # said once
    assert len([ln for ln in hub.lines if "ERROR" in ln]) == 1
    for _ in range(MOVED_FRAMES):  # fits again
        s.left_out, s.fit_report = [], {}
        job._check_moved()
    assert "MOVED" not in job.state()["numbers"]
    for _ in range(MOVED_FRAMES):  # two pieces alone disagreeing: which one is not known
        s.left_out, s.fit_report = ["m137"], {"moved_mm": {"m137": 30.0}, "conflict": ["b:reference", "m137"]}
        job._check_moved()
    assert "reference board and 137 disagree by 30 mm" in hub.lines[-1]
    # A new origin while running: the map file follows.
    job.edit_pieces("group", ["m136", "m137"])
    lines = job.edit_pieces("origin", "g:136+137")
    assert "origin now" in lines[0] and refmap.MarkerMap.load(path).extras["root"] == "g:136+137"
    assert refmap.origin(job.session.ref_map) == "g:136+137"


def test_points_move_with_the_wand_turned_moved_or_both(out):
    from spt.pose import Pose
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("grab", out / "projects")
    for name, xyz in (("a", [10, 0, 0]), ("b", [20, 0, 0]), ("c", [0, 50, 0])):
        project.add_point(name)
        for axis, v in zip("xyz", xyz):
            project.set_coordinate(name, axis, v)
    hub.project = project
    job = DigitizeJob({"probe": str(probe_file)})
    job.start(hub)
    job.session.tip_offset = np.zeros(3)
    job.ref_s = Pose(np.eye(3), np.zeros(3))
    job.probe_s = Pose(np.eye(3), np.array([15.0, 0, 0]))  # the tip at (15, 0, 0)
    with pytest.raises(ValueError, match="tick at least one"):
        job.grab("start", ["a", "b"], rotate=False, translate=False)
    job.grab("start", ["a", "b"])
    turn = np.array([[0.0, -1, 0], [1, 0, 0], [0, 0, 1]])  # 90 degrees about z
    job.probe_s = Pose(turn, np.array([15.0, 0, 5]))  # turned 90 about z at the tip, lifted 5
    R, t = job._grab_motion()
    assert np.allclose(R @ np.array([10.0, 0, 0]) + t, [15, -5, 5])  # turned about the tip, carried with it
    job.grab("drop")
    rows = {r["name"]: r["xyz"] for r in project.table()}
    assert np.allclose(rows["a"], [15, -5, 5]) and np.allclose(rows["b"], [15, 5, 5]) and rows["c"] == [0, 50, 0]
    project.undo()
    assert np.allclose({r["name"]: r["xyz"] for r in project.table()}["a"], [10, 0, 0])
    # Turn only: about the points' centre (15, 0, 0), wherever the tip goes.
    job.probe_s = Pose(np.eye(3), np.array([0.0, 0, 0]))
    job.grab("start", ["a", "b"], rotate=True, translate=False)
    job.probe_s = Pose(turn, np.array([100.0, 100, 0]))
    R, t = job._grab_motion()
    assert np.allclose(R @ np.array([10.0, 0, 0]) + t, [15, -5, 0])
    # Move only: the tip's shift, the wand's turn ignored.
    job.grab("cancel")
    job.probe_s = Pose(np.eye(3), np.array([0.0, 0, 0]))
    job.grab("start", ["c"], rotate=False, translate=True)
    job.probe_s = Pose(turn, np.array([1.0, 2, 3]))
    R, t = job._grab_motion()
    assert np.allclose(R @ np.array([0.0, 50, 0]) + t, [1, 52, 3])
    assert "c" in job.state()["numbers"]["moving with the wand"]
    job.grab("cancel")
    assert job.grabbed is None and project.table()[2]["xyz"] == [0, 50, 0]


def test_derive_tool_fed_by_touches_keeps_only_its_point(out):
    from spt.project import Project

    probe_file = out / "probes" / "s23.probe.json"
    calibrated_probe().save(probe_file)
    hub = FakeHub([source("cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    project = Project.create("touch", out / "projects")
    project.import_csv("name\nlisted\n")
    hub.project = project
    job = DigitizeJob({"auto_capture": "off", "probe": str(probe_file), "frames": 15})
    job.start(hub)
    targets = list(SCENE.target_points().values())[:3]
    with pytest.raises(ValueError, match="no derive tool"):
        job.touch_tool("make")
    with pytest.raises(ValueError, match="touch for"):
        job.touch_tool("start", "projection")
    job.touch_tool("start", "circle")
    assert job.touch_state() == {"kind": "circle", "names": [], "text": "0 touches (3 or more)", "ready": False}
    for i, target in enumerate(targets + targets[:1]):
        for n in range(3):
            job.process(hub.sources["cam"], 10 * i + n, photo_touching(target))
        job.action("add")
    assert job.touch_state()["names"] == ["circle touch 1", "circle touch 2", "circle touch 3", "circle touch 4"]
    job.message_until = 0  # past the "captured ..." message
    assert job.state()["hint"].startswith("circle: 4 touches (3 or more)")
    job.touch_tool("undo")  # the fourth: one too many
    assert job.touch_state()["ready"] and "circle touch 4" not in {q.name for q in project.points}
    made = job.touch_tool("make")
    assert made[0].startswith("circle 1: circle of circle touch 1") and job.touch_state() is None
    assert [q.name for q in project.points] == ["listed", "circle 1"]  # the touches are gone
    c = project.point("circle 1")
    assert c.derived["at"] and len(c.derived["used"]) == 3 and project.current == "listed"
    # Cancel drops the touches.
    job.touch_tool("start", "midpoint")
    for n in range(3):
        job.process(hub.sources["cam"], 100 + n, photo_touching(targets[0]))
    job.action("add")
    job.touch_tool("cancel")
    assert [q.name for q in project.points] == ["listed", "circle 1"] and job.touch_state() is None
