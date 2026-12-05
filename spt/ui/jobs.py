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
from pathlib import Path

import cv2
import numpy as np

from .. import paths
from ..boards import BOARDS
from ..detect import BoardDetector
from ..markermap import MarkerDetector
from ..pivot_session import PivotCam, PivotConfig, PivotSession
from ..probe import load_probe


class Job:
    name = "job"
    title = "Job"

    @classmethod
    def fields(cls) -> list[dict]:
        """The job's options for the page's form: name, label, type (select / number),
        default, and for a select its choices ([value, text] pairs)."""
        return []

    def __init__(self, options: dict | None = None):
        self.options = {f["name"]: f.get("default") for f in self.fields()}
        self.options.update({k: v for k, v in (options or {}).items() if v not in (None, "")})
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


def list_probes() -> list[Path]:
    """Probe files, newest first: marker maps (map-probe) and board probes (probe-image)."""
    found = list(Path(paths.PROBES).glob("*.map.json")) + list(Path(paths.PROBES).glob("*.probe.json"))
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def _num(options: dict, key: str, kind=float):
    try:
        return kind(options[key])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{key}: give a number") from None


class PivotJob(Job):
    """Pivot calibration with every open calibrated camera (spt.pivot_session): tilt
    the probe about its tip in a dent; Save writes the tip into the probe file."""

    name = "pivot"
    title = "Pivot"

    @classmethod
    def fields(cls) -> list[dict]:
        probes = [[str(p), p.name] for p in list_probes()]
        return [
            {"name": "probe", "label": "probe", "type": "select", "choices": probes,
             "default": probes[0][0] if probes else None},
            {"name": "tip", "label": "tip", "type": "select", "default": "keep",
             "choices": [["keep", "as in the file"], ["ball", "ball"], ["sharp", "sharp"]]},
            {"name": "ball_radius_mm", "label": "ball radius (mm)", "type": "number", "default": 5.0, "step": 0.01},
            {"name": "samples", "label": "samples needed", "type": "number", "default": 60, "step": 1},
            {"name": "spread", "label": "tilt needed (deg)", "type": "number", "default": 25.0, "step": 1},
            {"name": "max_residual", "label": "residual goal (mm)", "type": "number", "default": 1.0, "step": 0.1},
            {"name": "lift_mm", "label": "ball lifted at (mm)", "type": "number", "default": 2.0, "step": 0.1},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        if not o.get("probe"):
            raise ValueError("no probe file: make one with map-probe first")
        self.probe_path = str(o["probe"])
        if not Path(self.probe_path).is_file():
            raise ValueError(f"no probe file {self.probe_path}")
        if o.get("tip") not in ("keep", "ball", "sharp"):
            raise ValueError("tip: keep, ball or sharp")
        cfg = PivotConfig(samples=_num(o, "samples", int), spread=_num(o, "spread"),
                          max_residual=_num(o, "max_residual"), lift_mm=_num(o, "lift_mm"))
        self.ball_radius_mm = _num(o, "ball_radius_mm")
        sources = [s for s in hub.sources.values() if s.calib is not None]
        if not sources:
            raise ValueError("open a calibrated camera first (pick a calibration, then Open)")
        self.index = {s.key: i for i, s in enumerate(sources)}
        self.calib_paths = [s.calib_path for s in sources]
        self.session = PivotSession(load_probe(self.probe_path),
                                    [PivotCam(i, s.label, s.calib, s.phone) for i, s in enumerate(sources)],
                                    cfg, beep=hub.beep)
        skipped = [s.label for s in hub.sources.values() if s.calib is None]
        if skipped:
            hub.log(f"pivot: not using {', '.join(skipped)} (no calibration)")
        hub.log(f"pivot: {Path(self.probe_path).name} with {' + '.join(s.label for s in sources)}")

    def process(self, source, number: int, data) -> None:
        i = self.index.get(source.key)
        if i is not None:
            self.session.add(i, number, data)

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        i = self.index.get(source.key)
        if i is not None:
            self.session.draw(i, view, scale)

    def state(self) -> dict:
        return {"name": self.name, "title": self.title, "hint": self.session.hint(),
                "numbers": self.session.numbers(), "done": self.session.done}

    def finish(self, save: bool) -> list[str]:
        if not save:
            return ["cancelled, nothing saved"]
        tip = None if self.options["tip"] == "keep" else self.options["tip"]
        return self.session.save(self.probe_path, self.calib_paths, tip=tip, ball_radius_mm=self.ball_radius_mm)


JOBS = {j.name: j for j in (PreviewJob, PivotJob)}
