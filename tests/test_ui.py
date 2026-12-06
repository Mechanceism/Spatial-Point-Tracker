"""The browser UI: camera hub with a fake camera (synthetic board frames), the
Preview job, and the server's checks (key, cookie, Host, Origin, JSON)."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import threading
import time

import cv2
import numpy as np
import pytest
from synth import look_at, render

from spt.boards import REFERENCE
from spt.cameras import Frame
from spt.ui.hub import CameraHub, SourceSpec
from spt.ui.jobs import PreviewJob
from spt.ui.server import COOKIE, UIServer
from spt.ui.settings import Settings


def board_image() -> np.ndarray:
    w, h = REFERENCE.size_mm
    R, t = look_at(np.array([w / 2, h / 2, 0.0]), 10, -8, 600)
    return cv2.cvtColor(render([(REFERENCE, R, t)]), cv2.COLOR_GRAY2BGR)


IMAGE = board_image()


class FakeLive:
    def __init__(self, image=IMAGE, period=0.02):
        self.image = image
        self.period = period
        self.number = 0
        self.stopped = False

    def read(self, after: int = 0, timeout: float = 2.0) -> Frame:
        time.sleep(self.period)
        self.number += 1
        return Frame(self.image, self.number, time.perf_counter())

    def stop(self):
        self.stopped = True


def fake_opener(spec: SourceSpec, log):
    name = spec.camera or "cam"
    return name, f"Fake {name}", name.startswith("phone"), None, FakeLive()


class FakeScreen:
    def __init__(self):
        self.screens = {}
        self.stopped = False

    def monitors(self):
        return [{"index": 3, "name": r"\\.\DISPLAY3", "width": 1920, "height": 1080, "primary": False, "pitch_mm": 0.3},
                {"index": 1, "name": r"\\.\DISPLAY1", "width": 2560, "height": 1080, "primary": True, "pitch_mm": None}]

    def show(self, monitor, layout, pitch_mm):
        self.screens[monitor] = {"monitor": monitor, "layout": layout, "pitch_mm": pitch_mm, "size_ok": True,
                                 "scene": None, "order": len(self.screens) + 1}
        return self.screens[monitor]

    def hide(self, monitor=None):
        if monitor is None:
            self.screens.clear()
        else:
            self.screens.pop(monitor, None)

    def stop(self):
        self.stopped = True

    def states(self):
        return [self.screens[m] for m in sorted(self.screens)]

    def state(self):
        return max(self.screens.values(), key=lambda x: x["order"]) if self.screens else None

    @property
    def shown(self):
        return self.state()


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# -- hub + job ---------------------------------------------------------------------------

def test_hub_preview_job_sees_the_board():
    hub = CameraHub(opener=fake_opener)
    try:
        src = hub.open(SourceSpec(camera="nexigo"))
        hub.start_job(PreviewJob())
        assert wait_for(lambda: "nexigo" in hub.job.state()["numbers"])
        assert wait_for(lambda: "reference" in hub.job._seen["nexigo"]["boards"])
        assert "markers" in hub.state()["job"]["numbers"]["nexigo"]
        assert hub.state()["sources"][0]["key"] == "nexigo"

        # A live view is only encoded while someone watches.
        assert src.jpeg is None
        src.viewers += 1
        jpeg, n = hub.wait_jpeg(src, 0, timeout=3.0)
        assert jpeg is not None and n >= 1
        view = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert view.shape[1] == 960  # reduced from 1600 wide
        assert view.shape[0] == round(IMAGE.shape[0] * 960 / IMAGE.shape[1])
        src.viewers -= 1

        with pytest.raises(ValueError):
            hub.open(SourceSpec(camera="nexigo"))  # already open
        hub.stop_job(save=False)
        assert hub.job is None
    finally:
        hub.close_all()
    assert not hub.sources
    assert any("closed Fake nexigo" in line["text"] for line in hub.log_since(0))


def test_hub_one_phone_lens_at_a_time():
    hub = CameraHub(opener=fake_opener)
    try:
        hub.open(SourceSpec(camera="phone:main"))
        with pytest.raises(ValueError, match="one phone"):
            hub.open(SourceSpec(camera="phone:ultrawide"))
        assert hub.phone_status()["lens"] == "phone:main"
    finally:
        hub.close_all()


def test_job_error_is_logged_not_fatal():
    class Broken(PreviewJob):
        name = "broken"

        def process(self, source, number, data):
            raise RuntimeError("boom")

    hub = CameraHub(opener=fake_opener)
    try:
        src = hub.open(SourceSpec(camera="cam"))
        hub.start_job(Broken())
        assert wait_for(lambda: any("boom" in x["text"] for x in hub.log_since(0)))
        n = src.frames
        assert wait_for(lambda: src.frames > n + 3)  # still reading
    finally:
        hub.close_all()


# -- server ------------------------------------------------------------------------------

@pytest.fixture
def server(tmp_path):
    hub = CameraHub(opener=fake_opener)
    s = UIServer(hub, FakeScreen(), port=0, token="secret-key", webcams=lambda: [{"name": "NexiGo N60", "index": 0}],
                 settings=Settings(tmp_path / "settings.json"))
    s.start_background()
    yield s
    s.shutdown()
    s.close_devices()


def request(server, method, path, body=None, headers=None, cookie=True):
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    h = {"Host": f"127.0.0.1:{server.port}"}
    if cookie:
        h["Cookie"] = f"{COOKIE}={server.token}"
    if method == "POST":
        h["Origin"] = f"http://127.0.0.1:{server.port}"
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    out = r.status, dict(r.getheaders()), r.read()
    c.close()
    return out


def test_key_sets_cookie_and_page_needs_it(server):
    status, _, _ = request(server, "GET", "/", cookie=False)
    assert status == 403
    status, _, _ = request(server, "GET", "/?key=wrong", cookie=False)
    assert status == 403
    status, headers, _ = request(server, "GET", "/?key=secret-key", cookie=False)
    assert status == 303 and headers["Location"] == "/"
    cookie = headers["Set-Cookie"]
    assert f"{COOKIE}=secret-key" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    status, headers, body = request(server, "GET", "/")
    assert status == 200 and b"<title>SPT</title>" in body
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    status, _, body = request(server, "GET", "/static/app.js")
    assert status == 200 and b"EventSource" in body


def test_everything_else_needs_the_cookie(server):
    for path in ("/api/state", "/api/options", "/events", "/video/cam", "/static/app.js"):
        status, _, _ = request(server, "GET", path, cookie=False)
        assert status == 403, path
    status, _, _ = request(server, "GET", "/api/state", headers={"Cookie": f"{COOKIE}=nope"}, cookie=False)
    assert status == 403


def test_wrong_host_is_refused(server):
    # A page on another site whose name points at 127.0.0.1 (DNS rebinding) sends its own Host.
    status, _, _ = request(server, "GET", "/api/state", headers={"Host": f"evil.example:{server.port}"})
    assert status == 403
    status, _, _ = request(server, "GET", "/api/state", headers={"Host": f"localhost:{server.port}"})
    assert status == 200


def test_commands_need_origin_and_json(server):
    status, _, _ = request(server, "POST", "/api/job/start", {"name": "preview"},
                           headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _, _ = request(server, "POST", "/api/job/start", b"name=preview",
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 415
    status, _, _ = request(server, "POST", "/api/job/start", {"name": "preview"}, cookie=False)
    assert status == 403
    assert server.hub.job is None
    status, _, body = request(server, "POST", "/api/job/start", {"name": "nope"})
    assert status == 400 and b"no job" in body
    status, _, _ = request(server, "POST", "/api/nothing", {})
    assert status == 404


def test_static_cannot_leave_its_folder(server):
    for path in ("/static/../server.py", "/static/..%2Fserver.py", "/static/%2e%2e/hub.py", "/static/"):
        status, _, _ = request(server, "GET", path)
        assert status == 404, path


def test_open_camera_run_preview_and_watch(server):
    status, _, body = request(server, "GET", "/api/options")
    opts = json.loads(body)
    assert status == 200
    assert opts["webcams"][0]["name"] == "NexiGo N60"
    assert opts["monitors"][0]["index"] == 3
    assert "touch" in opts["layouts"]
    jobs = {j["name"]: j for j in opts["jobs"]}
    assert all(j["ready"] for j in jobs.values()) and "measure" in jobs
    assert "probe" in [f["name"] for f in jobs["pivot"]["fields"]]
    # Grouped (camera calibration, wand calibration, general use), each saying what it is for.
    assert opts["job_groups"] == ["Camera calibration", "Wand calibration", "Reference map", "General use"]
    assert all(j["group"] in opts["job_groups"] and len(j["description"]) > 40 for j in jobs.values())
    assert jobs["calibrate"]["group"] == "Camera calibration" and jobs["pivot"]["group"] == "Wand calibration"
    assert jobs["digitize"]["group"] == "General use"
    assert jobs["measure"]["group"] == "Wand calibration"  # the wand's check: in Calibrations
    assert [j for j in jobs if jobs[j]["group"] == "General use"] == ["preview", "digitize"]  # the top bar
    assert isinstance(opts["scenes"], dict)  # each scene's layout and board size, for the page
    assert jobs["calibrate"]["screen_layout"] == "calib" and jobs["measure"]["screen_layout"] == "measure"

    status, _, body = request(server, "POST", "/api/camera/open", {"camera": "nexigo"})
    assert status == 200 and json.loads(body)["opened"] == "nexigo"
    status, _, body = request(server, "POST", "/api/camera/open", {"camera": "nexigo"})
    assert status == 400 and b"already open" in body
    status, _, _ = request(server, "POST", "/api/job/start", {"name": "preview"})
    assert status == 200
    status, _, _ = request(server, "POST", "/api/screen/show", {"monitor": 3, "layout": "touch", "pitch_mm": 0.3})
    assert status == 200

    # MJPEG live view: read the first frame of the stream.
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    c.request("GET", "/video/nexigo", headers={"Host": f"127.0.0.1:{server.port}", "Cookie": f"{COOKIE}={server.token}"})
    r = c.getresponse()
    assert r.status == 200 and r.getheader("Content-Type").startswith("multipart/x-mixed-replace")
    assert r.fp.readline() == b"--frame\r\n"
    assert r.fp.readline() == b"Content-Type: image/jpeg\r\n"
    length = int(r.fp.readline().split(b":")[1])
    r.fp.readline()
    jpeg = r.fp.read(length)
    assert cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).shape[1] == 960
    assert server.hub.sources["nexigo"].viewers == 1
    r.close()
    c.close()
    assert wait_for(lambda: server.hub.sources["nexigo"].viewers == 0)

    # Server-Sent Events: state with the camera, the job's numbers, the screen, and the log.
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    c.request("GET", "/events", headers={"Host": f"127.0.0.1:{server.port}", "Cookie": f"{COOKIE}={server.token}"})
    r = c.getresponse()
    assert r.getheader("Content-Type") == "text/event-stream"
    msg = None
    for _ in range(40):
        line = r.fp.readline()
        if line.startswith(b"data: "):
            msg = json.loads(line[6:])
            if msg["state"]["job"] and msg["state"]["job"]["numbers"].get("nexigo"):
                break
    r.close()
    c.close()
    assert msg["state"]["sources"][0]["key"] == "nexigo"
    assert msg["state"]["screen"]["layout"] == "touch"
    assert "markers" in msg["state"]["job"]["numbers"]["nexigo"]
    assert any("opened Fake nexigo" in x["text"] for x in msg["log"])

    status, _, _ = request(server, "POST", "/api/job/stop", {"save": False})
    assert status == 200 and server.hub.job is None
    status, _, _ = request(server, "POST", "/api/camera/close", {"key": "nexigo"})
    assert status == 200 and not server.hub.sources
    status, _, _ = request(server, "POST", "/api/camera/close", {"key": "nexigo"})
    assert status == 404


def test_quit_stops_the_server(server):
    request(server, "POST", "/api/camera/open", {"camera": "cam"})
    live = server.hub.sources["cam"].live
    status, _, _ = request(server, "POST", "/api/shutdown", {})
    assert status == 200
    assert server.stopping.wait(5)
    server.close_devices()  # what `python -m spt ui` does once the server loop ends
    assert live.stopped and server.screen.stopped


def test_phone_view_by_its_encoded_name(server):
    # The page asks for /video/phone%3Amain (encodeURIComponent of 'phone:main').
    request(server, "POST", "/api/camera/open", {"camera": "phone:main"})
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    c.request("GET", "/video/phone%3Amain", headers={"Host": f"127.0.0.1:{server.port}", "Cookie": f"{COOKIE}={server.token}"})
    r = c.getresponse()
    assert r.status == 200
    assert r.fp.readline() == b"--frame\r\n"
    r.close()
    c.close()


def test_pivot_job_needs_a_calibrated_camera_and_keeps_running_if_save_fails(tmp_path, monkeypatch):
    from synth import K, SIZE

    from spt.calibration import CameraCalibration
    from spt.probe import screen_probe
    from spt.ui import jobs as jobs_mod
    from spt.ui.jobs import PivotJob

    probe = screen_probe("s23", 1080, 2340, 25.4 / 425)
    pfile = tmp_path / "s23.probe.json"
    probe.save(pfile)
    monkeypatch.setattr(jobs_mod.paths, "PROBES", tmp_path)
    assert PivotJob.fields()[0]["default"] == str(pfile)

    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))

    def opener(spec, log):
        name = spec.camera
        return name, f"Fake {name}", False, (calib if name == "cal" else None), FakeLive()

    hub = CameraHub(opener=opener)
    try:
        hub.open(SourceSpec(camera="plain"))
        hub.start_job(PreviewJob())
        with pytest.raises(ValueError, match="calibrated camera"):
            hub.start_job(PivotJob())
        assert hub.job.name == "preview"  # a refused job leaves the running one alone

        hub.open(SourceSpec(camera="cal"))
        hub.start_job(PivotJob({"tip": "ball"}))
        job = hub.job
        assert job.name == "pivot" and list(job.index) == ["cal"]
        assert wait_for(lambda: job.state()["numbers"]["Fake cal"].startswith(("none", "ok", "fast")))
        assert job.state()["hint"].startswith("show the probe")
        with pytest.raises(ValueError, match="not enough samples"):
            hub.stop_job(save=True)
        assert hub.job is job  # still running: keep tilting, then save again
        assert hub.stop_job(save=False) == ["cancelled, nothing saved"]
        assert hub.job is None
    finally:
        hub.close_all()


def test_settings_are_remembered_between_runs(server, tmp_path):
    request(server, "POST", "/api/camera/open", {"camera": "nexigo"})
    request(server, "POST", "/api/camera/open", {"camera": "phone:main"})
    request(server, "POST", "/api/camera/close", {"key": "nexigo"})
    request(server, "POST", "/api/screen/show", {"monitor": 3, "layout": "touch", "pitch_mm": 0.153})
    request(server, "POST", "/api/job/start", {"name": "preview", "options": {"x": 1}})
    status, _, body = request(server, "GET", "/api/settings")
    got = json.loads(body)
    assert status == 200
    assert got["cameras"] == [{"camera": "phone:main"}]  # closed ones are dropped
    assert got["screen"] == {"monitor": 3, "layout": "touch", "pitch_mm": 0.153}
    assert got["job"] == "preview" and got["jobs"]["preview"] == {"x": 1}
    # Quitting closes the cameras but keeps them as "open last" for Reopen.
    server.close_devices()
    again = Settings(tmp_path / "settings.json").get()
    assert again["cameras"] == [{"camera": "phone:main"}] and again["screen"]["layout"] == "touch"
    status, _, _ = request(server, "GET", "/api/settings", cookie=False)
    assert status == 403


def test_settings_file_damaged_or_missing(tmp_path):
    (tmp_path / "s.json").write_text("{not json")
    s = Settings(tmp_path / "s.json")
    assert s.get()["cameras"] == [] and s.get()["job"] == "preview"
    s.camera_opened({"calib": "a.calib.json", "camera": None})
    s.camera_opened({"calib": "a.calib.json"})  # same camera again: once, moved to the end
    assert Settings(tmp_path / "s.json").get()["cameras"] == [{"calib": "a.calib.json"}]


def test_project_commands(server, tmp_path, monkeypatch):
    from spt import paths
    monkeypatch.setattr(paths, "PROJECTS", tmp_path / "projects")
    status, _, body = request(server, "POST", "/api/project/add", {"name": "a"})
    assert status == 400 and b"no project open" in body
    assert request(server, "POST", "/api/project/new", {"name": "My part"})[0] == 200
    assert request(server, "POST", "/api/project/new", {"name": "My part"})[0] == 400  # exists
    status, _, body = request(server, "POST", "/api/project/import",
                              {"csv": "name,group,x,y,z\norigin,datum,0,0,0\nfront,datum,,,\nleft,datum,,,\n"})
    assert json.loads(body)["added"] == ["origin", "front", "left"]
    request(server, "POST", "/api/project/add", {"name": "hp", "group": "front left"})
    status, _, body = request(server, "POST", "/api/project/add", {})  # the page's Add point: needs Digitize
    assert status == 400 and b"start Digitize" in body
    request(server, "POST", "/api/project/rename", {"name": "hp", "new": "fl_upper"})
    request(server, "POST", "/api/project/select", {"name": "fl_upper"})
    # Ctrl / Shift click on the page: the selected points, drawn pink on the views (not saved).
    assert request(server, "POST", "/api/project/selection", {"names": ["origin", "front"]})[0] == 200
    assert server.hub.selected_points == {"origin", "front"}
    assert request(server, "POST", "/api/project/selection", {"names": "origin"})[0] == 400
    # Groups: put the selected points in one (a new name), rename it, move its points as one, ungroup.
    status, _, body = request(server, "POST", "/api/project/group", {"names": ["front", "left"]})
    assert status == 200 and json.loads(body)["group"] == "group 1"
    assert request(server, "POST", "/api/project/rename_group", {"group": "group 1", "new": "datum"})[0] == 400  # taken
    assert request(server, "POST", "/api/project/rename_group", {"group": "group 1", "new": "pair"})[0] == 200
    status, _, body = request(server, "POST", "/api/project/move", {"of": "pair", "offset": [1, 0, 0]})
    assert status == 400 and b"captured" in body  # nothing captured yet
    assert request(server, "POST", "/api/project/move", {"names": ["front"], "offset": ["a", 0, 0]})[0] == 400
    assert request(server, "POST", "/api/project/group", {"names": []})[0] == 400
    assert request(server, "POST", "/api/project/group", {"of": "pair", "group": ""})[0] == 200
    request(server, "POST", "/api/project/group", {"names": ["origin", "front", "left"], "group": "datum"})
    assert request(server, "POST", "/api/project/visible", {"name": "front", "visible": False})[0] == 200
    assert request(server, "POST", "/api/project/frame", {"origin": "origin", "x": "front", "xy": "left"})[0] == 200
    state = json.loads(request(server, "GET", "/api/state")[2])["project"]
    assert state["name"] == "My part" and state["current"] == "fl_upper"
    assert [p["name"] for p in state["points"]] == ["origin", "front", "left", "fl_upper"]
    assert [p["hidden"] for p in state["points"]] == [False, True, False, False]  # front's eye shut
    assert state["frame_error"].startswith("capture origin")
    status, _, body = request(server, "POST", "/api/project/export", {})
    assert status == 400 and b"capture origin" in body  # the 3-point frame's points not captured yet
    request(server, "POST", "/api/project/frame", {"origin": None})
    status, _, body = request(server, "POST", "/api/project/export", {})
    assert status == 200 and json.loads(body)["path"].endswith(".csv")
    assert request(server, "POST", "/api/project/remove", {"name": "fl_upper"})[0] == 200
    # Typing a coordinate (double-click in the list): a typed capture, the others kept at 0.
    assert request(server, "POST", "/api/project/set", {"name": "left", "axis": "y", "value": "12.5"})[0] == 200
    status, _, body = request(server, "POST", "/api/project/set", {"name": "left", "axis": "y", "value": "abc"})
    assert status == 400 and b"type a number" in body
    row = next(p for p in json.loads(request(server, "GET", "/api/state")[2])["project"]["points"]
               if p["name"] == "left")
    assert row["xyz"] == [0, 12.5, 0] and row["confidence"]["level"] == "typed"
    # Delete selected: several at once.
    request(server, "POST", "/api/project/add", {"name": "a1"})
    request(server, "POST", "/api/project/add", {"name": "a2"})
    assert request(server, "POST", "/api/project/remove", {"names": ["a1", "a2"]})[0] == 200
    names = [p["name"] for p in json.loads(request(server, "GET", "/api/state")[2])["project"]["points"]]
    assert names == ["origin", "front", "left"]
    opts =json.loads(request(server, "GET", "/api/options")[2])
    assert opts["projects"] == ["My part"]
    assert json.loads(request(server, "GET", "/api/settings")[2])["project"] == "My part"
    # The overlay's eyes (all points, the tip): in the state and remembered.
    eyes = lambda o: {k: o[k] for k in ("points", "tip")}  # noqa: E731
    assert eyes(json.loads(request(server, "GET", "/api/state")[2])["overlay"]) == {"points": True, "tip": True}
    status, _, body = request(server, "POST", "/api/overlay", {"tip": False})
    assert status == 200 and eyes(json.loads(body)["overlay"]) == {"points": True, "tip": False}
    # The View menu: point size settings, checked and clamped, remembered.
    o = json.loads(request(server, "POST", "/api/overlay",
                           {"size_mode": "fixed", "fixed_px": 14, "max_px": 9999, "min_px": "x", "labels": False,
                            "size_mode_typo": 1})[2])["overlay"]
    assert o["size_mode"] == "fixed" and o["fixed_px"] == 14 and o["max_px"] == 300 and o["min_px"] == 2
    assert o["labels"] is False and "size_mode_typo" not in o
    assert request(server, "POST", "/api/overlay", {"size_mode": "sideways"})[0] == 200  # ignored
    assert json.loads(request(server, "GET", "/api/settings")[2])["overlay"]["size_mode"] == "fixed"
    assert json.loads(request(server, "GET", "/api/settings")[2])["overlay"]["tip"] is False
    # Remembered: a new run opens it again.
    again = UIServer(CameraHub(opener=fake_opener), FakeScreen(), port=0, token="k",
                     settings=Settings(tmp_path / "settings.json"), webcams=lambda: [])
    try:
        assert again.hub.project is not None and again.hub.project.name == "My part"
        assert {k: again.hub.overlay[k] for k in ("points", "tip", "size_mode", "fixed_px")} ==             {"points": True, "tip": False, "size_mode": "fixed", "fixed_px": 14}
        assert again.hub.project.point("front").hidden
    finally:
        again.httpd.server_close()
    request(server, "POST", "/api/project/close", {})
    assert json.loads(request(server, "GET", "/api/state")[2])["project"] is None
    assert request(server, "POST", "/api/project/open", {"name": "nope"})[0] == 404


def test_preview_runs_whenever_no_other_job_does():
    hub = CameraHub(opener=fake_opener)
    hub.idle_job = PreviewJob
    hub.resume_idle()
    assert isinstance(hub.job, PreviewJob)
    other = PreviewJob()
    other.name = "other"
    hub.start_job(other)
    assert hub.job is other  # the preview made room
    hub.stop_job(save=False)
    assert isinstance(hub.job, PreviewJob) and hub.job is not other  # and came back
    hub.stop_job(save=False)
    assert hub.job is None  # stopping the preview itself leaves it stopped
    hub.resume_idle()
    hub.stop_job(save=False, resume=False)
    assert hub.job is None


def test_the_live_view_job_cant_be_stopped_from_the_page(server):
    server.hub.idle_job = PreviewJob
    server.hub.resume_idle()
    job = json.loads(request(server, "GET", "/api/state")[2])["job"]
    assert job["name"] == "preview" and job["can_stop"] is False and job["save_label"] == "Save"
    status, _, body = request(server, "POST", "/api/job/stop", {"save": True})
    assert status == 400 and b"start another job instead" in body
    assert isinstance(server.hub.job, PreviewJob)
    server.hub.stop_job(save=False, resume=False)


def test_preview_draws_the_wand_green_and_other_markers_yellow():
    from spt.probe import WAND_COLOR
    from spt.ui.jobs import MARKER_COLOR

    job = PreviewJob()
    square = [[100, 100], [200, 100], [200, 200], [100, 200]]
    other = [[400, 100], [500, 100], [500, 200], [400, 200]]
    job._seen["cam"] = {"markers": {66: np.array(square, float), 120: np.array(other, float)}, "boards": {},
                        "ms": 1.0, "sharp": None, "phone_ms": None, "ref": None}
    view = np.zeros((480, 960, 3), np.uint8)
    job.draw(type("S", (), {"key": "cam", "calib": None})(), view, 1.0)
    assert np.all(view[95:106, 140:160] == WAND_COLOR, axis=2).any()
    assert np.all(view[95:106, 440:460] == MARKER_COLOR, axis=2).any()
    assert not np.all(view[95:106, 140:160] == MARKER_COLOR, axis=2).any()


def test_nan_never_reaches_the_page():
    from spt.ui.server import to_json

    text = to_json({"xyz": [float("nan"), 1.0, float("inf")], "n": (2, float("-inf"))})
    assert json.loads(text) == {"xyz": [None, 1.0, None], "n": [2, None]}


def test_project_reference_pieces_listed_and_removed(server, tmp_path, monkeypatch):
    import numpy as np

    from spt import paths, refmap

    monkeypatch.setattr(paths, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(paths, "REFERENCE_MAPS", tmp_path / "maps")
    (tmp_path / "maps").mkdir()
    m = refmap.root_map(30.0, "bench")
    m.add_marker(136, 25.0, R=np.diag([1.0, -1.0, -1.0]), t=np.array([300.0, 40.0, 0.0]))
    m.save(tmp_path / "maps" / "bench.refmap.json")
    request(server, "POST", "/api/project/new", {"name": "Pieces"})
    assert json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"] is None  # board only
    server.hub.project.set_reference_map("bench.refmap.json")
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    assert ref["map"] == "bench.refmap.json" and [x["name"] for x in ref["pieces"]] == ["reference board", "136"]
    status, _, body = request(server, "POST", "/api/project/piece_remove", {"key": "b:reference"})
    assert status == 400 and b"origin" in body
    assert request(server, "POST", "/api/project/piece_remove", {"key": "m136"})[0] == 200
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    assert [(x["name"], bool(x.get("removed"))) for x in ref["pieces"]] == [("reference board", False), ("136", True)]
    assert request(server, "POST", "/api/project/piece_restore", {"key": "m136"})[0] == 200  # add back
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    assert [(x["name"], bool(x.get("removed"))) for x in ref["pieces"]] == [("reference board", False), ("136", False)]
    # Markers grouped into one piece, one taken out of it and back, then ungrouped.
    m = refmap.MarkerMap.load(tmp_path / "maps" / "bench.refmap.json")
    m.add_marker(137, 25.0, R=np.diag([1.0, -1.0, -1.0]), t=np.array([340.0, 40.0, 0.0]))
    m.save(tmp_path / "maps" / "bench.refmap.json")
    assert request(server, "POST", "/api/project/piece_group", {"keys": "m136"})[0] == 400
    status, _, body = request(server, "POST", "/api/project/piece_group", {"keys": ["m136", "m137"]})
    assert status == 200 and b"grouped 136, 137" in body
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    grp = [x for x in ref["pieces"] if x["kind"] == "group"]
    assert [x["name"] for x in ref["pieces"]] == ["reference board", "group 136+137"]
    assert [mb["name"] for mb in grp[0]["members"]] == ["136", "137"]
    assert request(server, "POST", "/api/project/piece_remove", {"key": "m137"})[0] == 200
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    assert [mb["out"] for mb in ref["pieces"][1]["members"]] == [False, True] and ref["pieces"][2]["removed"]
    assert request(server, "POST", "/api/project/piece_restore", {"key": "m137"})[0] == 200
    assert request(server, "POST", "/api/project/piece_ungroup", {"key": "g:136+137"})[0] == 200
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    assert [x["name"] for x in ref["pieces"]] == ["reference board", "136", "137"]
    # Another board made the origin: the map and the project's points move into its frame.
    from spt.boards import TARGET
    from spt.project import Capture

    m = refmap.MarkerMap.load(tmp_path / "maps" / "bench.refmap.json")
    m.add_board(TARGET, R=np.eye(3), t=np.array([250.0, 0.0, 0.0]))
    m.save(tmp_path / "maps" / "bench.refmap.json")
    project = server.hub.project
    project.add_point("P1")
    project.record("P1", Capture([260.0, 10.0, 0.0], 0.1, 5, "now", ref_map="bench.refmap.json"))
    status, _, body = request(server, "POST", "/api/project/piece_origin", {"key": "b:target"})
    assert status == 200 and b"origin now" in body and b"1 measured point" in body
    assert np.allclose(project.point("P1").xyz, [10.0, 10.0, 0.0])
    ref = json.loads(request(server, "GET", "/api/state")[2])["project"]["reference"]
    assert ref["pieces"][0]["name"] == "target board" and ref["pieces"][0]["origin"]
    assert request(server, "POST", "/api/project/piece_remove", {"key": "b:target"})[0] == 400  # the origin
    assert request(server, "POST", "/api/project/piece_origin", {"key": "m136"})[0] == 400  # a marker can't be
    assert request(server, "POST", "/api/project/piece_origin", {"key": "b:reference"})[0] == 200  # back
    assert np.allclose(project.point("P1").xyz, [260.0, 10.0, 0.0])
    # Undo / Redo (Edit menu): the last edits, newest first, pieces and points alike.
    state = lambda: json.loads(request(server, "GET", "/api/state")[2])["project"]
    assert state()["undo"] == "make reference board the origin" and state()["redo"] is None
    assert request(server, "POST", "/api/project/undo")[0] == 200  # the target board the origin again
    assert np.allclose(project.point("P1").xyz, [10.0, 10.0, 0.0]) and state()["redo"] == "make reference board the origin"
    assert request(server, "POST", "/api/project/undo")[0] == 200  # (the origin change before it)
    assert np.allclose(project.point("P1").xyz, [260.0, 10.0, 0.0])
    assert request(server, "POST", "/api/project/undo")[0] == 200  # the capture of P1
    assert project.point("P1").xyz is None and state()["undo"] == "add P1"
    assert request(server, "POST", "/api/project/redo")[0] == 200
    assert np.allclose(project.point("P1").xyz, [260.0, 10.0, 0.0])
    for _ in range(3):  # back past the capture, adding P1 and the ungroup: the group again
        assert request(server, "POST", "/api/project/undo")[0] == 200
    names = lambda: [x["name"] for x in state()["reference"]["pieces"]]
    assert names() == ["reference board", "target board", "group 136+137"] and not project.points
    assert request(server, "POST", "/api/project/redo")[0] == 200  # ungrouped again
    assert names() == ["reference board", "target board", "136", "137"]
    assert request(server, "POST", "/api/project/undo")[0] == 200
    assert request(server, "POST", "/api/project/piece_remove", {"key": "m136"})[0] == 200
    assert state()["redo"] is None  # a new edit drops what could be redone


def test_boards_window_downloads_makes_prints_and_knows_a_curved_monitor(server, tmp_path, monkeypatch):
    from spt import paths

    from spt import prints

    root = tmp_path / "print"
    monkeypatch.setattr(paths, "PROBES", tmp_path / "probes")  # no phone pictures
    monkeypatch.setattr(prints, "_included", [])
    monkeypatch.setattr(paths, "PRINT", root)
    monkeypatch.setattr(paths, "MARKERS_PRINT", root / "markers")
    (root / "boards").mkdir(parents=True)
    (root / "boards" / "boards_letter.pdf").write_bytes(b"%PDF-1.4 boards")
    opts = json.loads(request(server, "GET", "/api/options")[2])
    assert [f["path"] for f in opts["prints"]] == ["boards/boards_letter.pdf"] and "a4" in opts["papers"]
    assert {"calibrations", "webcams", "phone_lenses", "monitors", "layouts", "jobs"} <= set(opts)
    status, headers, body = request(server, "GET", "/api/download?path=boards/boards_letter.pdf")
    assert status == 200 and body == b"%PDF-1.4 boards" and "attachment" in headers["Content-Disposition"]
    assert request(server, "GET", "/api/download?path=../settings.json")[0] == 404
    assert request(server, "GET", "/api/download?path=boards/boards_letter.pdf", cookie=False)[0] == 403
    status, _, body = request(server, "POST", "/api/prints/board", {"layout": "target", "square_mm": 20, "paper": "a4"})
    assert status == 200 and json.loads(body)["path"] == "custom/target_20mm_a4.pdf"
    assert request(server, "POST", "/api/prints/board", {"layout": "reference", "square_mm": 90})[0] == 400
    status, _, body = request(server, "POST", "/api/prints/markers", {"sizes": [50], "pages": 1})
    assert status == 200 and json.loads(body)["path"].startswith("custom/markers_")
    assert json.loads(request(server, "GET", "/api/options")[2])["next_marker_id"] > 100
    status, _, body = request(server, "POST", "/api/prints/board",
                              {"layout": "new", "square_mm": 25, "columns": 6, "rows": 4, "paper": "letter"})
    assert status == 200 and json.loads(body)["path"].startswith("custom/board")
    status, _, body = request(server, "POST", "/api/prints/board",
                              {"layout": "new", "square_mm": 30, "columns": 12, "rows": 5, "paper": "letter"})
    assert status == 400 and b"too big for letter" in body
    # Sets: the markers and the new board made above, included; left out, included again, imported.
    sets = json.loads(request(server, "GET", "/api/options")[2])["sets"]
    assert len(sets) == 2 and all(x["included"] and x["json"] and x["pdf"] for x in sets)
    name = next(x["name"] for x in sets if x["name"].startswith("markers_"))
    assert request(server, "POST", "/api/sets/leave", {"name": name})[0] == 200
    assert not next(x for x in json.loads(request(server, "GET", "/api/options")[2])["sets"] if x["name"] == name)["included"]
    status, _, body = request(server, "POST", "/api/sets/include", {"name": name})
    assert status == 200 and "included" in json.loads(body)["lines"][0]
    assert request(server, "POST", "/api/sets/include", {"name": "../x"})[0] == 400
    text = (root / "custom" / f"{name}.set.json").read_text(encoding="utf-8")
    status, _, body = request(server, "POST", "/api/sets/import", {"text": text, "filename": "kept.set.json"})
    assert status == 200 and "here already" in json.loads(body)["lines"][0]
    assert request(server, "POST", "/api/sets/import", {"text": "{}"})[0] == 400
    status, _, body = request(server, "POST", "/api/sets/renumber", {"name": name})
    assert status == 200 and json.loads(body)["name"] != name
    # A project keeps the sets included while it is open; opening it includes them (the others left out).
    monkeypatch.setattr(paths, "PROJECTS", tmp_path / "projects")
    request(server, "POST", "/api/project/new", {"name": "A"})
    mine = sorted(x["name"] for x in json.loads(request(server, "GET", "/api/options")[2])["sets"] if x["included"])
    assert sorted(server.hub.project.sets) == mine and len(mine) == 3
    request(server, "POST", "/api/project/new", {"name": "B"})
    for n in mine:
        request(server, "POST", "/api/sets/leave", {"name": n})
    assert server.hub.project.sets == []
    request(server, "POST", "/api/project/open", {"name": "A"})
    assert sorted(prints.included_sets()) == mine
    request(server, "POST", "/api/project/open", {"name": "B"})
    assert prints.included_sets() == []
    # A curved monitor: kept per monitor; the boards shown on it say how far they bend.
    assert request(server, "POST", "/api/screen/curve", {"monitor": 3, "radius_mm": 100})[0] == 400
    assert request(server, "POST", "/api/screen/curve", {"monitor": 3, "radius_mm": 1800})[0] == 200
    assert json.loads(request(server, "GET", "/api/options")[2])["monitors"][0]["curve_mm"] == 1800
    request(server, "POST", "/api/screen/show", {"monitor": 3, "layout": "measure", "pitch_mm": 0.3})
    sc = json.loads(request(server, "GET", "/api/state")[2])["screen"]
    assert sc["curve_mm"] == 1800 and sc["bend"][0]["level"] == "bad"
    assert any("curved" in x["text"] for x in server.hub.log_since(0))
    assert request(server, "POST", "/api/screen/curve", {"monitor": 3, "radius_mm": 0})[0] == 200  # flat again
    assert "bend" not in json.loads(request(server, "GET", "/api/state")[2])["screen"]


def test_board_screens_one_per_monitor_the_same_board_said(monkeypatch, tmp_path):
    from spt.display import Monitor
    from spt.ui import screen as scr

    monkeypatch.setattr(scr, "list_monitors", lambda: [Monitor(1, "A", 0, 0, 2560, 1080, True),
                                                       Monitor(3, "B", 2560, 0, 1920, 1080, False)])
    bs = scr.BoardScreen(save_scenes=False)
    monkeypatch.setattr(bs, "_ensure_thread", lambda: None)  # no windows here
    from spt import paths

    monkeypatch.setattr(paths, "SCENES", tmp_path)
    saving = scr.BoardScreen()
    monkeypatch.setattr(saving, "_ensure_thread", lambda: None)
    saving.show(3, "measure", 0.153)
    saving.show(1, "measure", 0.2)  # the same layout on another monitor: its own scene file
    assert [Path(x["scene"]).name for x in saving.states()] == ["scene_measure_monitor1.json", "scene_measure.json"]
    bs.show(3, "reference", 0.153)
    bs.show(1, "target", 0.2)
    assert [(x["monitor"], x["layout"]) for x in bs.states()] == [(1, "target"), (3, "reference")]
    assert bs.state()["monitor"] == 3  # the jobs' screen: the one with the reference board
    shown = bs.show(1, "measure", 0.2)  # its reference board is on monitor 3 too: allowed, said
    assert shown["shared"] == [{"monitor": 3, "board": "reference", "layout": "reference"}]
    assert bs.state()["monitor"] == 1  # the latest with the reference board
    bs.show(3, "measure", 0.153)  # the same layout on two monitors: a scene file each
    assert [Path(x["scene"]).name if x["scene"] else None for x in bs.states()] == [None, None]  # (not saved here)
    bs.show(3, "calib", 0.153)  # another layout on the same monitor replaces its own
    bs.hide(3)
    assert bs.state()["monitor"] == 1 and len(bs.states()) == 1 and not bs.show(1, "measure", 0.2)["shared"]
    bs.hide()
    assert bs.states() == [] and bs.state() is None


def test_several_board_screens_over_the_api(server):
    assert request(server, "POST", "/api/screen/show", {"monitor": 3, "layout": "reference", "pitch_mm": 0.153})[0] == 200
    assert request(server, "POST", "/api/screen/show", {"monitor": 1, "layout": "target", "pitch_mm": 0.2})[0] == 200
    st = json.loads(request(server, "GET", "/api/state")[2])
    assert [x["monitor"] for x in st["screens"]] == [1, 3] and st["screen"]["monitor"] == 1  # (the fake: the latest)
    assert request(server, "POST", "/api/screen/hide", {"monitor": 1})[0] == 200
    st = json.loads(request(server, "GET", "/api/state")[2])
    assert [x["monitor"] for x in st["screens"]] == [3]
    assert request(server, "POST", "/api/screen/hide", {})[0] == 200
    assert json.loads(request(server, "GET", "/api/state")[2])["screens"] == []


def test_project_state_never_waits_for_the_job_while_holding_the_project(server, tmp_path):
    # A capture holds the job's lock and then records into the project (the project's
    # lock); the page's state must not hold the project's lock while asking the job
    # (both ways round deadlocked the UI: Touch with the wand, 2026-12-06).
    from spt.project import Project

    p = Project.create("locks", tmp_path / "projects")
    server.hub.project = p

    class Capturing:  # a running Digitize, as far as the page's state goes
        name, title, can_stop, save_label = "digitize", "Digitize", True, "Finish"

        def __init__(self):
            self.lock, self.project = threading.Lock(), p

        def touch_state(self):
            with self.lock:
                return None

    job = Capturing()
    server.hub.job = job
    job.lock.acquire()  # a capture under way...
    t = threading.Thread(target=server.project_state, daemon=True)
    t.start()
    time.sleep(0.2)
    got = p.lock.acquire(timeout=1.0)  # ...now wants the project: free
    try:
        assert got, "the page's state held the project's lock while waiting for the job"
    finally:
        if got:
            p.lock.release()
        job.lock.release()
        t.join(timeout=2.0)
        server.hub.job = None
    assert not t.is_alive()


def test_a_plane_box_over_the_api(server, tmp_path, monkeypatch):
    from spt import paths
    monkeypatch.setattr(paths, "PROJECTS", tmp_path / "projects")
    request(server, "POST", "/api/project/new", {"name": "Box"})
    for name, xyz in {"a": (0, 0, 0), "b": (100, 0, 0), "c": (100, 60, 0), "d": (0, 60, 0), "far": (150, 30, 40)}.items():
        request(server, "POST", "/api/project/import", {"csv": f"name\n{name}\n"})
        for axis, v in zip("xyz", xyz):  # typed, as by double-clicking in the list
            assert request(server, "POST", "/api/project/set", {"name": name, "axis": axis, "value": str(v)})[0] == 200
    status, _, body = request(server, "POST", "/api/project/derive", {"kind": "plane", "names": ["a", "b", "c", "d"]})
    assert status == 200 and json.loads(body)["names"] == ["plane 1"]
    status, _, body = request(server, "POST", "/api/project/derive", {"kind": "projection", "names": ["far", "plane 1"]})
    proj = json.loads(body)["names"][0]
    rows = lambda: {r["name"]: r for r in json.loads(request(server, "GET", "/api/state")[2])["project"]["points"]}  # noqa: E731
    assert rows()[proj]["xyz"][:2] == pytest.approx([150, 30], abs=1e-3)  # no box: anywhere on the plane
    assert request(server, "POST", "/api/project/plane_box", {"name": "plane 1", "names": ["a", "b", "c", "d"]})[0] == 200
    r = rows()
    assert r["plane 1"]["derived"]["bounds"] == ["a", "b", "c", "d"]
    assert r[proj]["xyz"][:2] == pytest.approx([100, 30], abs=1e-3)  # held at the box's edge
    status, _, body = request(server, "POST", "/api/project/plane_box", {"name": "a", "names": ["b", "c", "d"]})
    assert status == 400 and b"isn't a plane" in body
    assert request(server, "POST", "/api/project/plane_box", {"name": "plane 1", "names": "a"})[0] == 400
    assert request(server, "POST", "/api/project/plane_box", {"name": "plane 1", "names": []})[0] == 200
    assert "bounds" not in rows()["plane 1"]["derived"]
