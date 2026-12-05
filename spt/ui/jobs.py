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

from .. import digitize, paths, probemap
from ..boards import BOARDS, REFERENCE
from ..detect import BoardDetector
from ..display import Scene
from ..markermap import MarkerDetector, MarkerMap
from ..pivot_session import PivotCam, PivotConfig, PivotSession
from ..prism import DESIGNS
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

    actions: list[dict] = []  # extra buttons while running: [{"name", "label"}]

    def action(self, name: str) -> list[str]:
        raise ValueError(f"{self.name} has no action {name}")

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


def tip_text(path: Path) -> str:
    """What a probe file says about its tip, for the page."""
    try:
        tip = load_probe(path).tip
    except Exception:  # noqa: BLE001 - unreadable: just say so
        return "unreadable"
    kind = tip.kind or "sharp"
    text = f"ball, radius {tip.radius_mm:g} mm" if kind == "ball" else kind
    return text + ("" if tip.offset is not None else ", not pivoted yet")


def probe_choices() -> tuple[list[list[str]], dict[str, str]]:
    """Probe files as [value, text] choices, and each one's tip text."""
    probes = list_probes()
    tips = {str(p): tip_text(p) for p in probes}
    return [[str(p), p.name] for p in probes], tips


def camera_field(label: str = "camera") -> dict:
    """A camera to use: the page fills the choices from the open calibrated cameras."""
    return {"name": "camera", "label": label, "type": "camera", "default": ""}


def pick_source(hub, key: str | None):
    """The open calibrated camera `key`, or the first one when not given."""
    calibrated = [s for s in hub.sources.values() if s.calib is not None]
    if not calibrated:
        raise ValueError("open a calibrated camera first (pick a calibration, then Open)")
    if not key:
        return calibrated[0]
    src = hub.sources.get(key)
    if src is None or src.calib is None:
        raise ValueError(f"{key} is not an open calibrated camera")
    return src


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
        probes, tips = probe_choices()
        other = [["ball", "ball"], ["sharp", "sharp"]]
        return [
            {"name": "probe", "label": "probe", "type": "select", "choices": probes,
             "default": probes[0][0] if probes else None},
            # "keep" says what the chosen probe file has now.
            {"name": "tip", "label": "tip", "type": "select", "default": "keep",
             "choices": [["keep", "as in the file"]] + other,
             "choices_by": {"field": "probe",
                            "choices": {p: [["keep", f"as in the file ({t})"]] + other for p, t in tips.items()}}},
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


class MapProbeJob(Job):
    """Measure a printed prism probe's real marker layout with one camera
    (spt.probemap): turn the probe, holding still now and then; Save builds the map."""

    name = "map-probe"
    title = "Map probe"

    @classmethod
    def fields(cls) -> list[dict]:
        maps = [[str(p), f"{p.name} (re-measure from it)"] for p in sorted(Path(paths.PROBES).glob("*.map.json"))]
        return [
            camera_field(),
            {"name": "design", "label": "probe design", "type": "select", "default": "hex30",
             "choices": [[n, n] for n in DESIGNS]},
            {"name": "start", "label": "start from", "type": "select", "default": "",
             "choices": [["", "the design (nominal)"]] + maps},
            {"name": "views", "label": "views to aim for", "type": "number", "default": 40, "step": 1},
            {"name": "min_turn", "label": "new view turn (deg)", "type": "number", "default": 8.0, "step": 1},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        design = DESIGNS.get(o.get("design"))
        if design is None:
            raise ValueError(f"design: one of {', '.join(DESIGNS)}")
        self.src = pick_source(hub, o.get("camera"))
        start = MarkerMap.load(o["start"]) if o.get("start") else MarkerMap.from_prism(design)
        self.views = _num(o, "views", int)
        self.out = Path(paths.PROBES) / f"{design.name}.map.json"
        self.session = probemap.ProbeMapSession(design, start, self.src.calib, min_turn=_num(o, "min_turn"))
        self.detector = MarkerDetector()
        self.ids = set(design.ids)
        self.markers: dict = {}
        self.step = probemap.ProbeStep("none")
        self.message, self.message_until = "", 0.0
        hub.log(f"map probe: {design.name} with {self.src.label}; Save builds {self.out}"
                + (" (replaces the map there; a pivoted tip is kept)" if self.out.exists() else ""))

    def process(self, source, number: int, data) -> None:
        if source.key != self.src.key:
            return
        markers = {i: c for i, c in self.detector.detect(data).items() if i in self.ids}
        with self.lock:
            step = self.session.update(markers)
            self.markers, self.step = markers, step
            if step.state == "kept":
                self.message = f"view {len(self.session.frames)} kept (faces {', '.join(map(str, step.faces))})"
                self.message_until = time.perf_counter() + 1.5
                self.hub.beep(1400, 60)

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key != self.src.key:
            return
        with self.lock:
            probemap.draw_view(view, self.session, self.markers, self.step.state, scale)

    def state(self) -> dict:
        with self.lock:
            s, step = self.session, self.step
            enough = s.enough(self.views)
            weak, missing = s.coverage()
            hint = self.message if time.perf_counter() < self.message_until else probemap.HINTS.get(step.state, "")
            if enough:
                hint = "enough views - Save builds the map (more views still help)"
            numbers = {"views": f"{len(s.frames)} (aim {self.views})",
                       "markers now": f"{len(self.markers)}" + (f", fit {step.pose.rms_px:.2f} px" if step.pose else ""),
                       "faces needing views": ", ".join(map(str, weak)) or "none",
                       "neighbours never together": ", ".join(f"{a}-{b}" for a, b in missing) or "none"}
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers, "done": enough}

    def finish(self, save: bool) -> list[str]:
        if not save:
            return ["cancelled, nothing saved"]
        return probemap.build_map(self.session, self.out, self.src.label)


def list_scenes() -> list[Path]:
    return sorted(Path(paths.SCENES).glob("scene_*.json"))


class DigitizeJob(Job):
    """Capture probe-tip points in the reference board's frame with one camera
    (spt.digitize): touch a point and hold still; points are saved as they come."""

    name = "digitize"
    title = "Digitize"
    actions = [{"name": "undo", "label": "Undo last point"}]

    @classmethod
    def fields(cls) -> list[dict]:
        probes, tips = probe_choices()
        probes = [[p, f"{t} - {tips[p]}"] for p, t in probes]
        scenes = [[str(p), f"{p.name} (touch targets)"] for p in list_scenes()]
        return [
            camera_field(),
            {"name": "probe", "label": "probe", "type": "select", "choices": probes,
             "default": probes[0][0] if probes else None},
            {"name": "scene", "label": "board screen scene", "type": "select", "default": "",
             "choices": [["", "none (printed reference board)"]] + scenes},
            {"name": "ref_square_mm", "label": "reference square (mm)", "type": "number", "default": "", "step": 0.001,
             "placeholder": "from the scene / nominal"},
            {"name": "frames", "label": "frames per point", "type": "number", "default": 15, "step": 1},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        if not o.get("probe"):
            raise ValueError("no probe file")
        probe = load_probe(o["probe"])
        self.src = pick_source(hub, o.get("camera"))
        ref_square = float(o["ref_square_mm"]) if o.get("ref_square_mm") not in (None, "") else None
        targets = {}
        if o.get("scene"):
            scene = Scene.load(o["scene"])
            ref_b = scene.board("reference")
            if ref_b is None:
                raise ValueError("the scene has no reference board")
            ref_square = ref_square or ref_b.spec.square_mm
            targets = scene.target_points()
        self.session = digitize.DigitizeSession(self.src.calib, REFERENCE.scaled(ref_square), probe, targets,
                                                frames_per_point=_num(o, "frames", int))
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.points_csv = paths.measurement("points", f"points_{stamp}.csv")
        self.frames_csv = self.points_csv.with_name(self.points_csv.stem + "_frames.csv")
        self.step = digitize.DigitizeStep("none")
        self.message, self.message_until = "", 0.0
        hub.log(f"digitize: {Path(o['probe']).name} with {self.src.label}"
                + (f", {len(targets)} touch targets" if targets else "") + f"; points go to {self.points_csv}")

    def _say(self, text: str, seconds: float) -> None:
        self.message, self.message_until = text, time.perf_counter() + seconds

    def process(self, source, number: int, data) -> None:
        if source.key != self.src.key:
            return
        with self.lock:
            step = self.session.update(f"f{number}", data)
            self.step = step
            if step.state == "captured":
                text = digitize.captured_text(step.point)
                self._say(text, 3.0)
                self.hub.log(text)
                self.hub.beep(1400, 70)
                digitize.save_points(self.session, self.points_csv, self.frames_csv)  # saved as you go

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key != self.src.key:
            return
        with self.lock:
            digitize.draw(view, self.session, self.step, scale)

    def state(self) -> dict:
        with self.lock:
            step = self.step
            hint = self.message if time.perf_counter() < self.message_until else digitize.hint(step)
            tip_line, points_line = digitize.status_lines(self.session, step)
            numbers = {"tip": tip_line.removeprefix("tip").strip(" :"), "points": points_line.removeprefix("points ")}
            for p in self.session.points[-5:][::-1]:
                numbers[p.name] = (f"x {p.xyz[0]:.1f}  y {p.xyz[1]:.1f}  z {p.xyz[2]:.1f}  (spread {p.spread:.2f})"
                                   + (f"  err xy {np.linalg.norm(p.error[:2]):.2f} z {p.error[2]:+.2f}"
                                      if p.error is not None else ""))
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers, "done": False,
                "actions": self.actions}

    def action(self, name: str) -> list[str]:
        if name != "undo":
            return super().action(name)
        with self.lock:
            dropped = self.session.undo()
            if dropped is None:
                return ["no point to undo"]
            digitize.save_points(self.session, self.points_csv, self.frames_csv)
            self._say(f"removed {dropped.name} (point {dropped.number})", 2.5)
        self.hub.beep(500, 150)
        return [f"undo: removed {dropped.name}"]

    def finish(self, save: bool) -> list[str]:
        with self.lock:
            digitize.save_points(self.session, self.points_csv, self.frames_csv)
            return digitize.summary_lines(self.session, self.points_csv, self.frames_csv)


JOBS = {j.name: j for j in (PreviewJob, PivotJob, MapProbeJob, DigitizeJob)}
