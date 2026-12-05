"""Jobs: what the UI does with the camera frames (preview, pivot, digitize, ...).

Every job has the same shape, so the hub and the page treat them alike:

- ``start(hub)``: set up (load files, make the session objects);
- ``process(source, number, data)``: called from each camera's reader thread for
  every frame, with the full-resolution grayscale image, or the phone's own
  detections (spt.detect.Observed); update the numbers;
- ``draw(source, view, scale)``: draw on the reduced live view (``scale`` = view
  pixels per image pixel);
- ``state()``: numbers and a hint for the page (JSON);
- ``finish(save)``: stop; when saving, write the files and return log lines.

``process`` runs on several cameras' threads at once, so jobs guard their state.
"""

from __future__ import annotations

import threading
import time

import cv2
import numpy as np

from ..boards import BOARDS
from ..detect import BoardDetector
from ..markermap import MarkerDetector


class Job:
    name = "job"
    title = "Job"

    def __init__(self, options: dict | None = None):
        self.options = dict(options or {})
        self.lock = threading.Lock()
        self.hub = None
        self.started = time.time()

    def start(self, hub) -> None:
        self.hub = hub

    def process(self, source, number: int, data) -> None:
        pass

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        pass

    def state(self) -> dict:
        return {"name": self.name, "title": self.title, "hint": self.hint(), "numbers": {}}

    def hint(self) -> str:
        return ""

    def finish(self, save: bool) -> list[str]:
        return []


BOARD_COLORS = {"reference": (0, 220, 0), "target": (0, 200, 255), "probe": (255, 0, 255)}


class PreviewJob(Job):
    """Live detection on every open camera: markers (with IDs) and ChArUco board
    corners, how many, how long detection took, and image sharpness."""

    name = "preview"
    title = "Preview"

    def __init__(self, options: dict | None = None):
        super().__init__(options)
        self._markers = MarkerDetector()
        self._boards = {name: BoardDetector(spec) for name, spec in BOARDS.items()}
        self._seen: dict[str, dict] = {}  # source key -> latest numbers and detections

    def process(self, source, number: int, data) -> None:
        t0 = time.perf_counter()
        markers = self._markers.detect(data)
        boards = {}
        for name, det in self._boards.items():
            d = det.detect(data)
            if d is not None and len(d) > 0:
                boards[name] = d
        ms = (time.perf_counter() - t0) * 1000
        sharp = None
        if isinstance(data, np.ndarray):
            h, w = data.shape[:2]
            centre = data[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
            sharp = float(cv2.Laplacian(centre, cv2.CV_64F).var())
        with self.lock:
            self._seen[source.key] = {"markers": markers, "boards": boards, "ms": ms, "sharp": sharp,
                                      "phone_ms": getattr(data, "detect_ms", None)}

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        with self.lock:
            seen = self._seen.get(source.key)
        if seen is None:
            return
        thick = max(1, round(2 * scale * 2))
        for mid, c in seen["markers"].items():
            pts = np.round(np.asarray(c) * scale).astype(np.int32)
            cv2.polylines(view, [pts], True, (0, 220, 255), thick, cv2.LINE_AA)
            cv2.putText(view, str(mid), tuple(pts[0]), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 220, 255), 1, cv2.LINE_AA)
        for name, d in seen["boards"].items():
            color = BOARD_COLORS.get(name, (255, 255, 255))
            for x, y in np.asarray(d.corners).reshape(-1, 2):
                cv2.circle(view, (round(x * scale), round(y * scale)), 3, color, -1, cv2.LINE_AA)

    def state(self) -> dict:
        with self.lock:
            seen = dict(self._seen)
        numbers = {}
        for key, s in seen.items():
            boards = ", ".join(f"{n} {len(d)}" for n, d in s["boards"].items()) or "none"
            line = f"{len(s['markers'])} markers, boards: {boards}, detect {s['ms']:.0f} ms"
            if s["sharp"] is not None:
                line += f", sharpness {s['sharp']:.0f}"
            numbers[key] = line
        hint = "show markers or boards to the cameras" if not any(s["markers"] for s in seen.values()) else \
            "detections drawn on each view: markers yellow, board corners by board"
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers}


JOBS = {PreviewJob.name: PreviewJob}
