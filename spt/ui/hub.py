"""The camera hub: opens cameras on request and keeps them open while the UI runs.

Each open camera (a *source*) has a reader thread that takes its newest frame, lets
the current job process it (at full resolution, or the phone's own detections),
draws the job's overlay on a reduced copy, and JPEG-encodes that for the page's live
view when someone is watching. Cameras stay open across jobs, so switching from one
job to the next doesn't reopen them (nor restart the phone's camera).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .. import paths
from ..calibration import CameraCalibration
from ..cameras import FpsMeter
from ..digitize import POINT_STYLE

VIEW_WIDTH = 960  # live views are sent this wide
VIEW_FPS = 15.0  # at most this often per camera
JPEG_QUALITY = 80


@dataclass
class SourceSpec:
    """What to open: a camera by its calibration (preferred: jobs need one), or a
    camera by name / phone lens with no calibration."""
    calib: str | None = None  # calibration file
    camera: str | None = None  # camera name, or 'phone:main' etc.

    @classmethod
    def from_json(cls, d: dict) -> "SourceSpec":
        return cls(d.get("calib") or None, d.get("camera") or None)


@dataclass
class Source:
    key: str
    label: str
    phone: bool
    calib: CameraCalibration | None
    calib_path: str | None
    live: object  # LiveCamera / PhoneCamera: start() / read(after, timeout) / stop()
    meter: FpsMeter = field(default_factory=FpsMeter)
    error: str = ""
    frames: int = 0
    size: tuple[int, int] = (0, 0)
    viewers: int = 0
    jpeg: bytes | None = None
    jpeg_number: int = 0
    cond: threading.Condition = field(default_factory=threading.Condition)
    running: bool = True
    thread: threading.Thread | None = None
    last_encode: float = 0.0
    spec: SourceSpec | None = None  # how it was opened (remembered for Reopen)
    drawn: tuple | None = None  # where the job last drew the project's points: (view w, h, [(name, x, y, r)])

    def info(self) -> dict:
        return {"key": self.key, "label": self.label, "phone": self.phone, "fps": round(self.meter.fps, 1),
                "size": list(self.size), "calib": self.calib_path, "error": self.error, "frames": self.frames,
                "drawn": None if self.drawn is None else {
                    "w": self.drawn[0], "h": self.drawn[1],
                    "points": [[n, round(x, 1), round(y, 1), round(r, 1)] for n, x, y, r in self.drawn[2]]}}


def default_opener(spec: SourceSpec, log: Callable[[str], None] = print):
    """Open a real camera: (key, label, phone, calibration, live source)."""
    from ..cameras import LiveCamera, find_camera, list_cameras
    from ..phone import PhoneCamera, is_phone

    calib = CameraCalibration.load(spec.calib) if spec.calib else None
    query = spec.camera or (calib.camera.get("name") if calib else None)
    if not query:
        raise ValueError("say which camera: a calibration or a camera name")
    if is_phone(query):
        focus = calib.camera.get("focus_d") if calib else None
        live = PhoneCamera(query, focus=focus, log=log).start()
        return live.name, f"phone {live.role or ''} ({live.name})".replace("  ", " "), True, calib, live
    info = find_camera(query, list_cameras(with_modes=True, include_virtual=True))
    mode = info.best_mode()
    if calib is not None:
        w, h = calib.image_size
        fourcc = calib.camera.get("fourcc", "MJPG")
    else:
        w, h, fourcc = (mode.width, mode.height, mode.fourcc) if mode else (None, None, "MJPG")
    live = LiveCamera(info.index, w, h, mode.fps if mode else None, fourcc).start()
    key = info.name.split()[0].lower()
    return key, info.name, False, calib, live


def list_calibrations() -> list[dict]:
    """Calibration files the UI can open cameras by."""
    out = []
    for p in sorted(Path(paths.CALIBRATIONS).glob("*.calib.json")):
        try:
            c = CameraCalibration.load(p)
        except Exception:  # noqa: BLE001 - a broken file is just not offered
            continue
        if not c.camera.get("name"):  # old files without the camera's name can't open it
            continue
        out.append({"path": str(p), "name": p.name.removesuffix(".calib.json"),
                    "camera": c.camera.get("name"), "size": list(c.image_size), "role": c.camera.get("role")})
    return out


class CameraHub:
    """Open cameras, the current job, and a log, shared by the server's threads."""

    def __init__(self, opener: Callable[[SourceSpec, Callable[[str], None]], tuple] = default_opener, beep: Callable[[int, int], None] | None = None):
        self._opener = opener
        self.beep = beep or (lambda freq, ms: None)
        self.sources: dict[str, Source] = {}
        self.job = None  # spt.ui.jobs.Job
        self.screen_state: Callable[[], dict | None] = lambda: None  # what the board screen shows
        self.board_screen = None  # spt.ui.screen.BoardScreen: jobs that drive it (Calibrate on screen)
        self.selected_points: frozenset = frozenset()  # points selected on the page (drawn pink on the views)
        # What jobs draw on the views: the page's eyes, and how points are drawn (View menu).
        self.overlay = {"points": True, "tip": True, **POINT_STYLE}
        self.idle_job: Callable | None = None  # makes the job run when no other does (Preview)
        self.project = None  # spt.project.Project: Digitize captures into it when open
        self._lock = threading.RLock()
        self._log: deque[tuple[int, float, str]] = deque(maxlen=500)
        self._log_id = 0

    # -- log ------------------------------------------------------------------------
    def log(self, text: str) -> None:
        with self._lock:
            self._log_id += 1
            self._log.append((self._log_id, time.time(), text))

    def log_since(self, last_id: int) -> list[dict]:
        with self._lock:
            return [{"id": i, "t": t, "text": s} for i, t, s in self._log if i > last_id]

    # -- cameras ----------------------------------------------------------------------
    def open(self, spec: SourceSpec) -> Source:
        key, label, phone, calib, live = self._opener(spec, self.log)
        with self._lock:
            if key in self.sources:
                live.stop()
                raise ValueError(f"{label} is already open")
            if phone and any(s.phone for s in self.sources.values()):
                live.stop()
                raise ValueError("one phone lens at a time for now")
            src = Source(key, label, phone, calib, spec.calib, live, spec=spec)
            self.sources[key] = src
        src.thread = threading.Thread(target=self._read_loop, args=(src,), name=f"ui-{key}", daemon=True)
        src.thread.start()
        self.log(f"opened {label}" + (f" with {Path(spec.calib).name}" if spec.calib else " (no calibration)"))
        return src

    def close(self, key: str) -> "Source":
        with self._lock:
            src = self.sources.pop(key, None)
        if src is None:
            raise KeyError(key)
        src.running = False
        with src.cond:
            src.cond.notify_all()
        if src.thread is not None:
            src.thread.join(timeout=3.0)
        try:
            src.live.stop()
        except Exception as e:  # noqa: BLE001
            self.log(f"closing {src.label}: {e}")
        self.log(f"closed {src.label}")
        return src

    def close_all(self) -> None:
        for key in list(self.sources):
            self.close(key)

    def _read_loop(self, src: Source) -> None:
        last = 0
        while src.running:
            try:
                frame = src.live.read(after=last, timeout=2.0)
            except TimeoutError as e:
                link = getattr(src.live, "link", None)
                src.error = str(getattr(link, "error", "") or e)
                continue
            except Exception as e:  # noqa: BLE001 - keep the hub alive, show the error
                src.error = str(e)
                time.sleep(0.5)
                continue
            src.error = ""
            last = frame.number
            src.frames += 1
            src.meter.tick()
            image = frame.image
            src.size = (image.shape[1], image.shape[0])
            job = self.job
            if job is not None:
                observed = getattr(frame, "observed", None)
                data = observed if observed is not None else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                try:
                    job.process(src, frame.number, data)
                except Exception as e:  # noqa: BLE001
                    self.log(f"{job.name} on {src.label}: {e}")
            if src.viewers > 0 and time.perf_counter() - src.last_encode >= 1.0 / VIEW_FPS:
                src.last_encode = time.perf_counter()
                self._encode(src, image, job)

    def _encode(self, src: Source, image: np.ndarray, job) -> None:
        scale = min(1.0, VIEW_WIDTH / image.shape[1])
        view = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else image.copy()
        src.drawn = None  # (the job sets it again if it draws points)
        if job is not None:
            try:
                job.draw(src, view, scale)
            except Exception as e:  # noqa: BLE001
                self.log(f"{job.name} drawing on {src.label}: {e}")
        ok, buf = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if ok:
            with src.cond:
                src.jpeg = buf.tobytes()
                src.jpeg_number += 1
                src.cond.notify_all()

    def wait_jpeg(self, src: Source, after: int, timeout: float = 2.0) -> tuple[bytes | None, int]:
        """The live view's next JPEG (newer than `after`)."""
        with src.cond:
            if src.jpeg_number <= after:
                src.cond.wait(timeout)
            return src.jpeg, src.jpeg_number

    # -- jobs -------------------------------------------------------------------------
    def start_job(self, job) -> None:
        with self._lock:
            job.start(self)  # may refuse (missing camera, file...): the current job stays
            if self.job is not None:
                self.stop_job(save=False, resume=False)
            self.job = job
        self.log(f"{job.name}: started")

    def stop_job(self, save: bool, resume: bool = True) -> list[str]:
        """Finish the job (saving or not). If finishing fails (e.g. not enough samples
        to save), the job keeps running and the error goes to the caller. Then the idle
        job (Preview) takes over again, unless it was the one stopped or ``resume`` is
        False."""
        with self._lock:
            job = self.job
        if job is None:
            return []
        lines = job.finish(save)
        with self._lock:
            if self.job is job:
                self.job = None
        for line in lines:
            self.log(f"{job.name}: {line}")
        self.log(f"{job.name}: {'saved' if save else 'stopped'}")
        if resume and self.idle_job is not None and job.name != getattr(self.idle_job, "name", None):
            self.resume_idle()
        return lines

    def resume_idle(self) -> None:
        """Start the idle job (Preview) if no job is running."""
        with self._lock:
            if self.idle_job is None or self.job is not None:
                return
            try:
                self.start_job(self.idle_job())
            except Exception as e:  # noqa: BLE001 - only a convenience
                self.log(f"preview: {e}")

    # -- state for the page ------------------------------------------------------------
    def phone_status(self) -> dict | None:
        src = next((s for s in self.sources.values() if s.phone), None)
        if src is None:
            return None
        link = getattr(src.live, "link", None)
        hello = getattr(link, "hello", None) or {}
        status = getattr(link, "status", None) or {}
        return {"version": hello.get("version"), "lens": src.key, "camera": status.get("camera"),
                "thermal": status.get("thermal", {}), "camera_fps": status.get("camera_fps")}

    def state(self) -> dict:
        with self._lock:
            sources = [s.info() for s in self.sources.values()]
            job = self.job
        js = None
        if job is not None:
            js = job.state()
            js["can_stop"] = getattr(job, "can_stop", True)
            js["save_label"] = getattr(job, "save_label", "Save")
        return {"sources": sources, "phone": self.phone_status(), "overlay": dict(self.overlay), "job": js}
