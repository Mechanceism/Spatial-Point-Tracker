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
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from .. import digitize, guided, live_measure, multi, paths, probemap, refmap
from ..boards import BOARDS, REFERENCE
from ..detect import BoardDetector
from ..calibration import CameraCalibration
from ..display import LAYOUTS, Scene
from ..markermap import MarkerDetector, MarkerMap, observe_boards, observe_markers
from ..measure import PointMeasurer
from ..pivot_session import PivotCam, PivotConfig, PivotSession
from ..pose import PoseSmoother, estimate_pose, relative_pose
from ..prism import DESIGNS
from ..probe import REFERENCE_COLOR, WAND_COLOR, draw_detection, load_probe


GROUPS = ("Camera calibration", "Wand calibration", "Reference map", "General use")
ROOT_KEY = refmap.ROOT
SMOOTH_FRAMES = 8  # frames the overlay's poses are averaged over (display only)
MOVED_FRAMES = 8  # frames in a row a reference piece is off from the others before it counts as moved


def board_scene(hub, choice: str | None) -> str | None:
    """The scene file whose reference board a job uses: '' = automatic (the board
    screen's when it is showing, else the printed board: None), 'printed' = None, or a
    scene file."""
    if choice == "printed":
        return None
    if choice:
        return choice
    shown = getattr(hub, "screen_state", lambda: None)()
    return shown.get("scene") if shown else None


def board_choices(scenes: list) -> list:
    return ([["", "automatic: the board screen's when it is showing, else printed"],
             ["printed", "printed (30 mm squares, or the size given)"]]
            + [[str(p), f"board screen: {p.stem.removeprefix('scene_')} layout"] for p in scenes])


class Job:
    name = "job"
    title = "Job"
    group = "General use"  # one of GROUPS: where the page lists it
    can_stop = True  # Preview: no (it is what runs when nothing else does)
    screen_layout: str | None = None  # the board screen layout this job suggests
    save_label = "Save"  # the Save button's word (Digitize: Finish - its points are saved as they come)
    description = ""  # what it is for, for the page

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


BOARD_COLORS = {"reference": REFERENCE_COLOR, "target": (0, 200, 255), "probe": (255, 0, 255)}
WAND_IDS = {i for d in DESIGNS.values() for i in d.ids}  # the printed wands' marker IDs
MARKER_COLOR = (0, 220, 255)  # BGR yellow: other markers


class PreviewJob(Job):
    """Live detection on every open camera: markers (with IDs) and ChArUco board
    corners, how many, how long detection took, and image sharpness."""

    name = "preview"
    title = "Preview"
    description = ("Check what each camera sees: markers with their IDs, board corners, detection "
                   "time and sharpness. Runs by itself whenever no other job does.")
    can_stop = False

    def __init__(self, options: dict | None = None):
        super().__init__(options)
        self._markers = MarkerDetector()
        self._boards = {name: BoardDetector(spec) for name, spec in BOARDS.items()}
        self._seen: dict[str, dict] = {}  # source key -> latest numbers and detections
        self._ref_pose: dict = {}  # BoardSpec -> its detector: the reference for the project's points
        self._scene_ref: tuple = (None, None)  # ((scene file, mtime), its reference board spec)
        self._smooth: dict[str, PoseSmoother] = {}  # per camera: the reference pose, steadied
        self._maps: dict[str, MarkerMap | None] = {}  # reference maps by file name (None: unreadable)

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
        ref = self._smooth.setdefault(source.key, PoseSmoother(SMOOTH_FRAMES, hold_s=HOLD_S)).update(
            self._reference_pose(source, boards, markers))
        with self.lock:
            self._seen[source.key] = {"markers": markers, "boards": boards, "ms": ms, "sharp": sharp,
                                      "phone_ms": getattr(data, "detect_ms", None), "ref": ref}

    def _points(self) -> list:
        """The open project's visible points, if the overlay shows points."""
        hub = self.hub
        if hub is None or getattr(hub, "project", None) is None or not getattr(hub, "overlay", {}).get("points", True):
            return []
        return hub.project.overlay_points()

    def _reference_pose(self, source, boards: dict, markers: dict):
        """The reference board's pose in a calibrated camera (to place the project's
        points), with the square size the captures were measured with, or from the
        reference map they were measured with."""
        if getattr(source, "calib", None) is None or not self._points():
            return None
        base = self.hub.project.base_frame()
        if base is not None and base.startswith("camera:"):  # measured from one camera: shown in that one
            return digitize.CAMERA if base == f"camera: {source.label}" else None
        name = self.hub.project.reference_map()
        mmap = self._map(name) if name else None
        if mmap is not None:
            obs = observe_boards({k: d for k, d in boards.items() if f"b:{k}" in mmap.elements})
            groups = refmap.groups_of(mmap)
            grouped = {i for e in groups.values() for i in e.group["ids"]}
            obs.update(refmap.group_obs(observe_markers({i: c for i, c in markers.items()
                                                         if f"m{i}" in mmap.elements or i in grouped}), groups))
            return refmap.locate_map(mmap, obs, source.calib)
        det = boards.get("reference")
        if det is None:
            return None
        square = self.hub.project.reference_square_mm()
        spec = self._screen_reference(square) or REFERENCE.scaled(square)
        if spec not in self._ref_pose:
            self._ref_pose[spec] = BoardDetector(spec)
        return estimate_pose(self._ref_pose[spec], det, source.calib)

    def _screen_reference(self, square: float | None):
        """The board screen's reference board (bent on a curved screen), if the points
        were measured with a board of its size."""
        shown = getattr(self.hub, "screen_state", lambda: None)()
        path = (shown or {}).get("scene")
        if not path:
            return None
        try:
            key = (path, Path(path).stat().st_mtime)
            if self._scene_ref[0] != key:
                b = Scene.load(path).board("reference")
                self._scene_ref = (key, b.spec if b is not None else None)
        except (OSError, ValueError, KeyError):
            return None
        spec = self._scene_ref[1]
        if spec is None or (square is not None and abs(spec.square_mm - square) > 0.01):
            return None
        return spec

    def _map(self, name: str) -> MarkerMap | None:
        if name not in self._maps:
            try:
                self._maps[name] = MarkerMap.load(Path(paths.REFERENCE_MAPS) / name)
            except (OSError, ValueError, KeyError):
                self._maps[name] = None
        return self._maps[name]

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        with self.lock:
            seen = self._seen.get(source.key)
        if seen is None:
            return
        markers = seen["markers"]
        draw_detection(view, {i: c for i, c in markers.items() if i in WAND_IDS}, WAND_COLOR, scale)
        draw_detection(view, {i: c for i, c in markers.items() if i not in WAND_IDS}, MARKER_COLOR, scale)
        for name, d in seen["boards"].items():
            color = BOARD_COLORS.get(name, (255, 255, 255))
            for x, y in np.asarray(d.corners).reshape(-1, 2):
                cv2.circle(view, (round(x * scale), round(y * scale)), 3, color, -1, cv2.LINE_AA)
        points = self._points()
        if seen.get("ref") is not None and points:
            digitize.draw_lines(view, source.calib, seen["ref"], self.hub.project.overlay_lines(), scale)
            drawn = digitize.draw_points(view, source.calib, seen["ref"], points, scale, getattr(self.hub, "overlay", None),
                                         getattr(self.hub, "selected_points", ()))
            source.drawn = (view.shape[1], view.shape[0], drawn)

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
            "detections drawn on each view: the wand's markers green, others yellow, board corners by board"
        if self._points() and not any(s.get("ref") is not None for s in seen.values()):
            hint += "; the project's points show when a calibrated camera sees the reference board"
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


def camera_field(label: str = "camera", any_camera: bool = False) -> dict:
    """A camera to use: the page fills the choices from the open (calibrated, unless
    `any_camera`) cameras."""
    return {"name": "camera", "label": label, "type": "camera", "default": "", "any": any_camera}


def pick_source(hub, key: str | None, any_camera: bool = False):
    """The open (calibrated) camera `key`, or the first one when not given."""
    usable = [s for s in hub.sources.values() if any_camera or s.calib is not None]
    if not usable:
        raise ValueError("open a camera first" if any_camera else
                         "open a calibrated camera first (pick a calibration, then Open)")
    if not key:
        return usable[0]
    src = hub.sources.get(key)
    if src is None or not (any_camera or src.calib is not None):
        raise ValueError(f"{key} is not an open {'' if any_camera else 'calibrated '}camera")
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
    group = "Wand calibration"
    description = ("Find the wand's tip, after mapping it or when the tip changed: rest the tip in a "
                   "dent and tilt the wand around it (two cameras are more accurate). Save writes the "
                   "tip into the wand's file.")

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
    group = "Wand calibration"
    description = ("Once per new wand (printed or rebuilt): turn it in front of one calibrated camera, "
                   "holding still now and then, to measure where its markers really are. Save writes "
                   "the wand's marker map. Then run Pivot.")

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


class MapReferenceJob(Job):
    """Measure where the printed boards and loose markers really are, together
    (spt.refmap): film them with one camera, holding still now and then; Save builds
    the reference map."""

    name = "map-reference"
    title = "Map reference"
    group = "Reference map"
    description = ("Once per setup of printed pieces: stick the reference board, the target board and loose "
                   "markers around the object (flat, not moving). Film them with one calibrated camera, holding "
                   "still now and then with two or more pieces in view, each new piece together with mapped ones. "
                   "Save writes the reference map; Digitize then measures from whichever pieces are in view.")

    @classmethod
    def fields(cls) -> list[dict]:
        maps = [[str(p), f"add to {p.name.removesuffix(refmap.SUFFIX)}"] for p in refmap.list_maps()[::-1]]
        return [
            camera_field(),
            {"name": "map_name", "label": "map name", "type": "text", "default": "reference"},
            {"name": "start", "label": "start from", "type": "select", "default": "",
             "choices": [["", "a new map (the reference board)"]] + maps},
            {"name": "views", "label": "views to aim for", "type": "number", "default": 30, "step": 1},
            {"name": "min_turn", "label": "new view turn (deg)", "type": "number", "default": 8.0, "step": 1},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        name = "".join(ch for ch in str(o.get("map_name") or "reference").strip() if ch.isalnum() or ch in " _-")
        if not name:
            raise ValueError("map name: letters, digits, space, _ or -")
        self.src = pick_source(hub, o.get("camera"))
        start = MarkerMap.load(o["start"]) if o.get("start") else None
        self.views = _num(o, "views", int)
        self.out = refmap.map_path(name)
        self.session = refmap.RefMapSession(self.src.calib, start, min_turn=_num(o, "min_turn"))
        self.observer = refmap.RefObserver(self.session.catalog, self.session.map)
        self.obs: dict = {}
        self.step = refmap.RefStep("none")
        self.message, self.message_until = "", 0.0
        hub.log(f"map reference: {len(self.session.catalog.elements)} printed pieces known "
                f"(reference + target boards, loose markers); {self.src.label}; Save builds {self.out}"
                + (" (replaces the map there)" if self.out.exists() else ""))
        if getattr(hub, "screen_state", lambda: None)():
            hub.log("map reference: WARNING the board screen is showing: its reference board has the same "
                    "markers as the printed one - hide it while mapping")

    def process(self, source, number: int, data) -> None:
        if source.key != self.src.key:
            return
        obs, _ = self.observer.observe(data)
        with self.lock:
            step = self.session.update(obs)
            self.obs, self.step = obs, step
            if step.state == "kept":
                text = f"view {len(self.session.views)} kept"
                if step.added:
                    text += ": mapped " + ", ".join(refmap.piece_name(k) for k in step.added)
                self.message, self.message_until = text, time.perf_counter() + (3.0 if step.added else 1.5)
                self.hub.beep(1600 if step.added else 1400, 60)
                if step.added:
                    self.hub.log(f"map reference: {text}")

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key != self.src.key:
            return
        with self.lock:
            refmap.draw_view(view, self.session, self.obs, self.step.state, scale)

    def state(self) -> dict:
        with self.lock:
            s, step = self.session, self.step
            thin, unlinked = s.coverage()
            enough = len(s.views) >= self.views and len(s.map.elements) >= 2 and not thin
            hint = self.message if time.perf_counter() < self.message_until else refmap.HINTS.get(step.state, "")
            if unlinked and step.state in ("same", "kept") and time.perf_counter() >= self.message_until:
                hint = (f"not mapped yet: {', '.join(refmap.piece_name(k) for k in unlinked)} - show each together "
                        "with mapped pieces, from two or more angles")
            if enough and not unlinked:
                hint = "enough views - Save builds the map (more views still help)"
            names = lambda keys: ", ".join(refmap.piece_name(k) for k in keys) or "none"  # noqa: E731
            numbers = {"views": f"{len(s.views)} (aim {self.views})",
                       "mapped": f"{len(s.map.elements)}: {names(sorted(s.map.elements))}",
                       "seen, not mapped yet": names(unlinked),
                       "need more views": names(thin),
                       "in view now": names(sorted(self.obs)) + (f"   (map fit {step.pose.rms_px:.2f} px)"
                                                                 if step.pose is not None else "")}
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers, "done": enough}

    def finish(self, save: bool) -> list[str]:
        if not save:
            return ["cancelled, nothing saved"]
        return refmap.build_map(self.session, self.out, self.src.label)


def list_scenes() -> list[Path]:
    return sorted(Path(paths.SCENES).glob("scene_*.json"))


class DigitizeJob(Job):
    """Capture probe-tip points in the reference board's frame with one camera
    (spt.digitize): touch a point and hold still; points are saved as they come."""

    name = "digitize"
    title = "Digitize"
    save_label = "Finish"
    description = ("Measure points: touch a point with the wand's tip and hold still. Points go into "
                   "the open project (or a points file). The view shows the tip and the points.")
    actions = [{"name": "add", "label": "Add point here"}, {"name": "undo", "label": "Undo last point"}]
    clock = staticmethod(time.perf_counter)  # frame times (tests replace it)
    ref_map_name: str | None = None  # the reference map measured from (file name), if one
    learner_on = True  # learning new reference pieces (the Learn button)

    @classmethod
    def fields(cls) -> list[dict]:
        probes, tips = probe_choices()
        probes = [[p, f"{t} - {tips[p]}"] for p, t in probes]
        return [
            camera_field(),
            {"name": "probe", "label": "probe", "type": "select", "choices": probes,
             "default": probes[0][0] if probes else None},
            {"name": "scene", "label": "reference board", "type": "select", "default": "",
             "choices": board_choices(list_scenes())
             + [[str(p), f"reference map: {p.name.removesuffix(refmap.SUFFIX)}"] for p in refmap.list_maps()[::-1]]},
            {"name": "ref_square_mm", "label": "reference square (mm)", "type": "number", "default": "", "step": 0.001,
             "placeholder": "from the scene / nominal"},
            {"name": "frames", "label": "frames per point", "type": "number", "default": 15, "step": 1},
            {"name": "measure_from", "label": "measure from", "type": "select", "default": "reference",
             "choices": [["reference", "the reference board (recommended)"],
                         ["camera", "the camera: no board, the camera must not move"]]},
            {"name": "learn", "label": "new reference pieces", "type": "select", "default": "on",
             "choices": [["on", "learn: a printed piece seen with the reference joins it"],
                         ["off", "ignore"]]},
            {"name": "auto_capture", "label": "auto-capture", "type": "select", "default": "off",
             "choices": [["off", "off: only Add point records"], ["on", "on: holding still records a point"]]},
            {"name": "smooth", "label": "view smoothing (frames)", "type": "number", "default": SMOOTH_FRAMES,
             "step": 1},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        if not o.get("probe"):
            raise ValueError("no probe file")
        self.camera_frame = o.get("measure_from") == "camera"
        probe = load_probe(o["probe"])
        self.src = pick_source(hub, o.get("camera"))
        ref_square = float(o["ref_square_mm"]) if o.get("ref_square_mm") not in (None, "") else None
        targets = {}
        # The board's real size matters: a board screen layout's squares are not the printed
        # board's 30 mm, and a wrong size moves every point as the camera moves.
        shown = getattr(hub, "screen_state", lambda: None)()
        scene_file = o.get("scene") or ""
        if scene_file == "" and not self.camera_frame and board_scene(hub, ""):
            scene_file = board_scene(hub, "")
            hub.log(f"digitize: the board screen shows '{shown['layout']}': using its reference board")
        elif scene_file == "" and not self.camera_frame and refmap.printed_maps():
            scene_file = str(refmap.printed_maps()[-1])  # automatic, no board screen: the newest printed map
            hub.log(f"digitize: automatic: the newest reference map, {Path(scene_file).name}")
        elif scene_file == "printed" and shown and not self.camera_frame:
            hub.log(f"digitize: the board screen is showing '{shown['layout']}', but the printed board's size "
                    "is used: if the board in view is the screen's, pick 'automatic'")
        ref_map = None
        self.map_file = None
        if scene_file.endswith(refmap.SUFFIX) and not self.camera_frame:
            self.map_file = Path(scene_file)
            ref_map = MarkerMap.load(scene_file)
            if ref_map.extras.get("kind") != "reference":
                raise ValueError(f"{Path(scene_file).name} is not a reference map")
            self.ref_map_name = Path(scene_file).name
            hub.log(f"digitize: reference map {ref_map.name}: "
                    + ", ".join(refmap.piece_name(k) for k in sorted(ref_map.elements))
                    + "; points are measured from whichever of them are in view (one board, or two markers)")
            if shown and ref_map.extras.get("root_source") != "board screen":
                hub.log("digitize: WARNING the board screen is showing: its reference board has the same markers "
                        "as the printed one - hide it while using the printed pieces")
            scene_file = ""
        on_screen = scene_file not in ("", "printed")  # the board screen's reference board
        ref_spec = None  # the reference board itself (the board screen's: bent on a curved screen)
        if scene_file not in ("", "printed"):
            scene = Scene.load(scene_file)
            ref_b = scene.board("reference")
            if ref_b is None:
                raise ValueError("the scene has no reference board")
            ref_square = ref_square or ref_b.spec.square_mm
            ref_spec = replace(ref_b.spec.scaled(ref_square), bend_mm=ref_b.spec.bend_mm)
            if scene.curve_mm:
                hub.log(f"digitize: the board screen is curved (radius {scene.curve_mm:g} mm): its boards are "
                        "measured bent, where they really are")
            targets = scene.target_points()
            # Loose markers learned on an earlier run with this layout: measure from them too.
            layout = Path(scene_file).stem.removeprefix("scene_")
            for mp in refmap.screen_maps(layout, ref_square)[::-1][:1]:
                ref_map, self.map_file = MarkerMap.load(mp), mp
                self.ref_map_name = mp.name
                hub.log(f"digitize: reference map {mp.name} (the board screen's {layout} board + "
                        f"{len(ref_map.elements) - 1} learned pieces)")
        # Learning new pieces: printed pieces seen with the reference join it as Digitize
        # runs (a reference map grows; the frame stays the reference board's). With the
        # board screen, only loose markers: its boards have the printed boards' IDs.
        self.learner = None
        self.learned: list[str] = []
        self.root_extras = ({"root_source": "board screen", "root_layout": Path(scene_file).stem.removeprefix("scene_"),
                             "root_square_mm": round(float(ref_square), 4)} if on_screen else
                            {"root_source": "printed"})
        if o.get("learn", "on") == "on" and not self.camera_frame:
            start_map = ref_map or refmap.root_map(ref_square or REFERENCE.square_mm,
                                                   f"{hub.project.name if getattr(hub, 'project', None) else 'digitize'}",
                                                   ref_spec)
            self.learner = refmap.RefMapSession(self.src.calib, start_map,
                                                exclude={k for k in ("b:target",) if on_screen})
            ref_map = self.learner.map
            hub.log("digitize: learning new reference pieces: a printed piece seen with the reference, the camera "
                    "still, joins it" + (" (loose markers only: the board screen shows the boards)" if on_screen else ""))
        pieces = self.learner.catalog if self.learner is not None else None  # live: its groups follow
        self.session = digitize.DigitizeSession(self.src.calib, ref_spec or REFERENCE.scaled(ref_square), probe, targets,
                                                frames_per_point=_num(o, "frames", int),
                                                camera_frame=self.camera_frame, ref_map=ref_map,
                                                ref_pieces=pieces,
                                                auto_capture=o.get("auto_capture") == "on")
        n = _num(o, "smooth", int) if o.get("smooth") not in (None, "") else SMOOTH_FRAMES
        hold = self.session.max_gap_s  # missed for a moment: shown where it was last seen
        self.smooth_ref, self.smooth_probe = PoseSmoother(n, hold_s=hold), PoseSmoother(n, hold_s=hold)
        self.in_gap = False  # the board or the wand missed for a moment (the gap is filled in when back)
        self.ref_s = self.probe_s = None  # the steadied poses (overlay, live numbers)
        self.board_seen = None  # the steadied board pose last seen (to check the camera stayed put)
        # Reference pieces found moved: frames in a row left out (negative: fitting again), warned once.
        self.moved_streak: dict[str, int] = {}
        self.moved_warned: set[str] = set()
        self.moved_mm: dict[str, float | None] = {}
        self.moved_text = ""
        # Points moved with the wand: {"names", "rotate", "translate", "R0", "tip0", "centre"} while grabbed.
        self.grabbed: dict | None = None
        # A derive tool fed by touches (touch_tool): {"kind", "names" (the touch points), "current"}.
        self.touch: dict | None = None
        self.small = None  # the latest picture, small (to check the camera stayed put)
        self.wait_since = None  # (small picture, board pose) when the first waiting point was taken
        self.base = f"camera: {self.src.label}" if self.camera_frame else "reference"
        if not self.camera_frame and ref_map is None:
            hub.log(f"digitize: reference board squares {self.session.reference.square_mm:.3f} mm")
        stamp = time.strftime("%Y%m%d_%H%M%S")
        # With a project open, captures go into it (named by its current point) and the
        # session's raw logs into its folder.
        self.project = hub.project
        if self.project is not None and self.map_file is not None:
            self.project.set_reference_map(self.map_file.name)
        if self.project is not None:
            base = self.project.base_frame()
            if base is not None and base != self.base:
                from ..project import describe_base
                raise ValueError(f"project {self.project.name} is measured from {describe_base(base)}: "
                                 f"pick that in 'measure from', or use another project")
            self.points_csv = self.project.folder / f"digitize_{stamp}.csv"
        else:
            self.points_csv = paths.measurement("points", f"points_{stamp}.csv")
        self.frames_csv = self.points_csv.with_name(self.points_csv.stem + "_frames.csv")
        self.probe_name = Path(o["probe"]).name
        tip = probe.tip
        self.tip_text = f"ball r{tip.radius_mm:g}" if tip.kind == "ball" else (tip.kind or "sharp")
        self.step = digitize.DigitizeStep("none")
        self.message, self.message_until = "", 0.0
        hub.log(f"digitize: {self.probe_name} with {self.src.label}"
                + (f", {len(targets)} touch targets" if targets else "") + f"; points go to {self.points_csv}"
                + (f"; project {self.project.name}, next point {self.project.current or '(all captured)'}"
                   if self.project is not None else ""))

    def _say(self, text: str, seconds: float) -> None:
        self.message, self.message_until = text, time.perf_counter() + seconds

    def process(self, source, number: int, data) -> None:
        if source.key != self.src.key:
            return
        with self.lock:
            now = self.clock()
            step = self.session.update(f"f{number}", data, now)
            self.in_gap = step.state == "gap"
            if not self.in_gap:  # a flicker keeps the last step (hint, numbers) until it is resolved
                self.step = step
            self.ref_s = self.smooth_ref.update(self.session.last_ref, now)
            self.probe_s = self.smooth_probe.update(self.session.last_probe, now)
            if self.ref_s is not None:
                self.board_seen = self.ref_s
            if self.learner is not None and self.learner_on:
                self._learn()
            self._check_moved()
            if isinstance(data, np.ndarray) and data.ndim == 2:
                h, w = data.shape
                self.small = cv2.resize(data, (CHECK_WIDTH, round(CHECK_WIDTH * h / w)),
                                        interpolation=cv2.INTER_AREA).astype(np.float32)
            if step.state == "captured":
                try:
                    self._to_project(step.point)
                except ValueError as e:  # measured from something else than the project's points
                    self.session.undo()
                    self._say(str(e), 5.0)
                    self.hub.log(f"digitize: {e}")
                    return
                text = digitize.captured_text(step.point)
                self._say(text, 3.0)
                self.hub.log(text)
                self.hub.beep(1400, 70)
                digitize.save_points(self.session, self.points_csv, self.frames_csv)  # saved as you go

    def _check_moved(self) -> None:
        """A reference piece left out (off from the others) frame after frame has moved
        (or was measured wrong): say so once, as an error, until it fits again."""
        rep = self.session.fit_report
        bad = set(self.session.left_out) | set(rep.get("conflict", []))
        seen = set(self.session.last_obs or {})
        for k in list(self.moved_streak):
            if k in seen and k not in bad:  # fits again
                self.moved_streak[k] = min(-1, self.moved_streak[k] - 1)
                if self.moved_streak[k] <= -MOVED_FRAMES:
                    del self.moved_streak[k]
                    self.moved_warned.discard(k)
        for k in bad:
            self.moved_streak[k] = max(0, self.moved_streak.get(k, 0)) + 1
            self.moved_mm[k] = rep.get("moved_mm", {}).get(k)
        due = sorted(k for k in bad if self.moved_streak[k] >= MOVED_FRAMES and k not in self.moved_warned)
        if not due:
            return
        self.moved_warned |= set(due)
        name = refmap.piece_name
        org = refmap.origin(self.session.ref_map)
        conflict = rep.get("conflict", [])
        if set(due) & set(conflict) and len(conflict) == 2:
            a, b = conflict
            mm = self.moved_mm.get(a) or self.moved_mm.get(b)
            text = (f"ERROR: {name(a)} and {name(b)} disagree" + (f" by {mm:.0f} mm" if mm else "")
                    + ": one of them has moved. Show a third piece to tell which, or put it back; "
                    "points measured meanwhile may be off")
        else:
            parts = []
            for k in due:
                mm = self.moved_mm.get(k)
                parts.append(name(k) + (f" ({mm:.0f} mm off)" if mm else "") + (" - the ORIGIN" if k == org else ""))
            text = ("ERROR: reference piece moved: " + ", ".join(parts) + ". It is left out now (red); points "
                    "measured from it alone since it moved are off. "
                    + ("The other pieces keep the frame: put the origin back, or make another piece the origin."
                       if org in due else "Moved for good? Remove it (✕): it is learned again where it is now."))
        self.moved_text = text
        self._say(text, 10.0)
        self.hub.log(f"digitize: {text}")
        self.hub.beep(300, 400)

    def _learn(self) -> None:
        """Feed the pieces in view to the learner; save the grown map when one joins."""
        shown = getattr(self.hub, "screen_state", lambda: None)()
        if shown and not self.learner.exclude:  # a board screen shown now: its boards would be taken as printed
            return
        step = self.learner.update(self.session.last_obs or {})
        if not step.added:
            return
        self.learned += step.added
        path = self._save_map()
        text = ("learned " + ", ".join(refmap.piece_name(k) for k in step.added)
                + f": it now carries the reference too (saved to {path.name})")
        self._say(text, 5.0)
        self.hub.log(f"digitize: {text}")
        self.hub.beep(1600, 90)

    def _save_map(self) -> Path:
        """Save the reference (grown) as a reference map; captures from now on name it."""
        m = self.learner.map
        m.extras.update({"kind": "reference", "camera": self.src.label})
        m.extras.setdefault("root", ROOT_KEY)  # the origin (changed with 'make origin')
        for k, v in self.root_extras.items():
            m.extras.setdefault(k, v)
        if self.map_file is None:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            self.map_file = refmap.map_path(f"{m.name} {stamp}")
            m.name = self.map_file.name.removesuffix(refmap.SUFFIX)
        self.map_file.parent.mkdir(parents=True, exist_ok=True)
        m.save(self.map_file)
        self.ref_map_name = self.map_file.name
        if self.project is not None:
            self.project.set_reference_map(self.map_file.name)
        return self.map_file

    def reference_pieces(self) -> dict | None:
        """The reference in use, for the Project panel: the map, its pieces, new ones seen."""
        m = self.session.ref_map
        if m is None or self.camera_frame:
            return None
        unlinked = self.learner.coverage()[1] if self.learner is not None and self.learner_on else []
        return {"map": self.map_file.name if self.map_file is not None else None,
                "source": self.root_extras.get("root_source", "printed"), "live": True,
                "learning": self.learner is not None and self.learner_on,
                "pieces": refmap.pieces_info(m), "seen": [refmap.piece_name(k) for k in unlinked]}

    def edit_pieces(self, op: str, arg) -> list[str]:
        """Change the reference's pieces while measuring (refmap.edit_reference: remove,
        restore, group, ungroup); saved at once."""
        with self.lock:
            shift = refmap.origin_transform(self.session.ref_map, arg) if op == "origin" else None
            if self.learner is not None:
                lines = refmap.edit_reference(self.learner, op, arg, self.session.last_obs)
            elif self.session.ref_map is not None:
                lines = refmap.edit_reference(self.session.ref_map, op, arg)
            else:
                raise ValueError("no reference map in use")
            if self.map_file is None and self.learner is not None:
                self._save_map()
            elif self.map_file is not None:
                self.session.ref_map.save(self.map_file)
            if op == "remove":
                self.learned = [k for k in self.learned if k != arg]
            if shift is not None:  # a new origin: what was being collected was in the old frame
                self.session.reframed(*shift)
                self.smooth_ref.poses.clear()
                self.ref_s = self.board_seen = None
                self.moved_streak.clear()
        for ln in lines:
            self.hub.log(f"digitize: {ln}")
        return lines

    def remove_piece(self, key: str) -> list[str]:
        return self.edit_pieces("remove", key)

    def put_back_piece(self, key: str) -> list[str]:
        return self.edit_pieces("restore", key)

    def _to_project(self, point) -> None:
        """Name the capture after the project's current point and record it there; with
        no point waiting it becomes a new point (P1, P2, ...)."""
        from ..project import Capture

        p = self.project
        if p is None:
            return
        if self.touch is not None:  # a touch for the derive tool: a point of its own
            name = p._free(f"{self.touch['kind']} touch")
            p.select(p.add_point(name).name)
            self.touch["names"].append(name)
        elif p.current is None:
            p.select(p.add_point().name)
        point.label = p.current
        p.record(p.current, Capture([round(float(v), 4) for v in point.xyz], round(point.spread, 4),
                                    len(point.samples), time.strftime("%Y-%m-%d %H:%M:%S"), self.src.label,
                                    self.probe_name, self.tip_text, self.points_csv.name,
                                    None if self.camera_frame else self.session.reference.square_mm, self.base,
                                    ref_map=self.ref_map_name))
        self.hub.log(f"project {p.name}: {point.label} captured; next "
                     + (p.current or "a new point"))

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key != self.src.key:
            return
        overlay = getattr(self.hub, "overlay", {})
        points = self.project.overlay_points() if self.project is not None else None
        waiting = self.project.waiting_points() if self.project is not None else []
        with self.lock:
            motion = self._grab_motion() if self.grabbed is not None and points else None
            moved = None
            if motion is not None:  # grabbed points drawn where they would go
                held = set(self.grabbed["names"])
                moved = {q.name: motion[0] @ q.xyz + motion[1] for q in self.project.points
                         if q.name in held and q.xyz is not None}
                points = [(n, moved.get(n, xyz), cur) for n, xyz, cur in points]
            lines = self.project.overlay_lines(moved) if self.project is not None else None
            drawn = digitize.draw(view, self.session, self.step, scale, points=points,
                                  show_points=overlay.get("points", True), show_tip=overlay.get("tip", True),
                                  ref_pose=self.ref_s, probe_pose=self.probe_s, style=overlay,
                                  selected=getattr(self.hub, "selected_points", ()), lines=lines)
            if waiting and overlay.get("points", True):  # camera coordinates: no board needed
                drawn = drawn + [(n.removesuffix(" (waiting)"), x, y, r) for n, x, y, r in digitize.draw_points(
                    view, self.src.calib, digitize.CAMERA, [(f"{n} (waiting)", xyz, True) for n, xyz in waiting],
                    scale, overlay)]
        source.drawn = (view.shape[1], view.shape[0], drawn)

    def state(self) -> dict:
        with self.lock:
            step = self.step
            hint = self.message if time.perf_counter() < self.message_until else digitize.hint(step)
            p = self.project
            waiting = self.session.auto_capture and (step.state == "moving" or (step.state == "none" and not step.reason))
            if p is not None and waiting and time.perf_counter() >= self.message_until:
                hint = (f"touch {p.current} and hold still" if p.current
                        else f"touch a new point and hold still (it becomes {p.new_name()})")
            if self.touch is not None and time.perf_counter() >= self.message_until:
                hint = f"{self.touch['kind']}: " + self.touch_text() + (
                    " - touch the next spot and hold still" if self.session.auto_capture else " - touch the next spot, Add point")
            tip_line, points_line = digitize.status_lines(self.session, step)
            numbers = {"tip": tip_line.removeprefix("tip").strip(" :"), "points": points_line.removeprefix("points ")}
            if step.sample is not None and self.ref_s is not None and self.probe_s is not None:
                t = relative_pose(self.ref_s, self.probe_s).apply(self.session.tip_offset)  # steadied
                numbers["tip"] = f"x {t[0]:7.1f}  y {t[1]:7.1f}  z {t[2]:6.1f} mm"
            if self.camera_frame:
                numbers["measured from"] = "the camera (keep it still)"
            if self.session.filled_frames:
                numbers["frames kept across flickers"] = str(self.session.filled_frames)
            ref = self.session.last_ref
            if self.session.ref_map is not None and ref is not None and not self.camera_frame:
                numbers["reference fit"] = f"{ref.rms_px:.2f} px (limit {self.session.ref_limit_px:g})"
            if self.moved_warned:
                numbers["MOVED"] = ", ".join(
                    refmap.piece_name(k) + (f" ({self.moved_mm[k]:.0f} mm)" if self.moved_mm.get(k) else "")
                    for k in sorted(self.moved_warned))
            if self.session.left_out:
                off = ", ".join(refmap.piece_name(k) for k in self.session.left_out)
                numbers["left out (off from the others)"] = off
                if time.perf_counter() >= self.message_until:
                    hint = (f"{off} (red) is not where the reference says: left out. Moved, or learned wrong? "
                            "Remove it (Reference pieces, ✕); placed somewhere new, it is learned again")
            if self.learner is not None:
                mapped = sorted(self.learner.map.elements)
                numbers["reference pieces"] = ", ".join(refmap.piece_name(k) for k in mapped)
                _, unlinked = self.learner.coverage()
                if unlinked and self.learner_on:
                    numbers["new pieces seen"] = ", ".join(refmap.piece_name(k) for k in unlinked)
                    if time.perf_counter() >= self.message_until and step.sample is not None:
                        hint = (f"new piece {refmap.piece_name(unlinked[0])}: keep the camera still a moment with it "
                                "and the reference in view (a small marker may need a second camera angle)")
            probe = self.session.last_probe
            if step.sample is None and probe is not None:
                # The wand is seen but there is no board: its tip in the camera's frame.
                t = (self.probe_s or probe).apply(self.session.tip_offset)
                numbers["tip, camera frame (not recorded)"] = f"x {t[0]:7.1f}  y {t[1]:7.1f}  z {t[2]:6.1f} mm"
            if p is not None:
                numbers["next point"] = p.current or "-"
                waiting_pts = p.waiting_points()
                if waiting_pts:
                    numbers["waiting for the board"] = ", ".join(n for n, _ in waiting_pts)
                    if self.session.last_ref is None:
                        hint = (f"don't move the camera: {len(waiting_pts)} point(s) wait for the board "
                                "to come back into view")
                    else:
                        check, still = self.camera_check()
                        numbers["camera check"] = check + ("  - looks still" if still else "  - THE CAMERA SEEMS TO HAVE MOVED")
                        if time.perf_counter() >= self.message_until:
                            hint = ("the board is back: if the camera didn't move, press 'Camera didn't move: join'"
                                    if still else "the camera seems to have moved: discard the waiting points, "
                                    "or join them only if you are sure it did not")
            for p in self.session.points[-5:][::-1]:
                numbers[p.name] = (f"x {p.xyz[0]:.1f}  y {p.xyz[1]:.1f}  z {p.xyz[2]:.1f}  (spread {p.spread:.2f})"
                                   + (f"  err xy {np.linalg.norm(p.error[:2]):.2f} z {p.error[2]:+.2f}"
                                      if p.error is not None else ""))
        if self.grabbed is not None:
            numbers["moving with the wand"] = ", ".join(self.grabbed["names"][:8]) + (
                ", ..." if len(self.grabbed["names"]) > 8 else "")
        auto = self.session.auto_capture
        actions = [self.actions[0], {"name": "auto", "label": f"Auto-capture: {'on' if auto else 'off'}",
                                     "pressed": auto}, self.actions[1]]
        if self.learner is not None:
            actions.append({"name": "learn", "label": f"Learn new pieces: {'on' if self.learner_on else 'off'}",
                            "pressed": self.learner_on})
        n_wait = len(self.project.waiting_points()) if self.project is not None else 0
        if n_wait:
            actions += [{"name": "join", "label": f"Camera didn't move: join {n_wait}",
                         "disabled": self.session.last_ref is None},
                        {"name": "discard", "label": f"Discard {n_wait} waiting"}]
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers, "done": False,
                "actions": actions}

    # -- moving points with the wand ---------------------------------------------------------------
    def _wand(self):
        """The wand now (steadied) in the frame the points are measured in: (R, tip) or None."""
        if self.probe_s is None:
            return None
        if self.camera_frame:
            pose = self.probe_s
        elif self.ref_s is None:
            return None
        else:
            pose = relative_pose(self.ref_s, self.probe_s)
        return pose.R, pose.apply(self.session.tip_offset)

    def _grab_motion(self):
        """The grabbed points' move since the grab (X -> R X + t), from the wand now; None
        when the wand (or the board) isn't seen."""
        g, now = self.grabbed, self._wand()
        if g is None or now is None:
            return None
        R1, tip1 = now
        Rd = R1 @ g["R0"].T if g["rotate"] else np.eye(3)
        if g["translate"]:  # carried by the tip (and turned about it)
            return Rd, tip1 - Rd @ g["tip0"]
        return Rd, g["centre"] - Rd @ g["centre"]  # turned in place, about the points' centre

    def grab(self, op: str, names: list[str] | None = None, rotate: bool = True, translate: bool = True) -> list[str]:
        """start: the points follow the wand (drawn where they would go); drop: they stay
        there (new captures, Undo brings them back); cancel: they don't move."""
        if self.project is None:
            raise ValueError("no project open")
        with self.lock:
            if op == "start":
                if not (rotate or translate):
                    raise ValueError("turn, move or both: tick at least one")
                now = self._wand()
                if now is None:
                    raise ValueError("show the wand" + ("" if self.camera_frame else " and the reference") +
                                     " first: the points follow it from where it is when grabbed")
                pts = [p for p in self.project.points if p.name in set(names or []) and p.xyz is not None]
                if not pts:
                    raise ValueError("none of these points is captured yet")
                self.grabbed = {"names": [p.name for p in pts], "rotate": rotate, "translate": translate,
                                "R0": now[0], "tip0": now[1], "centre": np.mean([p.xyz for p in pts], axis=0)}
                how = " and ".join(w for w, on in (("turn", rotate), ("move", translate)) if on)
                text = f"{len(pts)} point(s) follow the wand ({how}): Drop to leave them there, Cancel to put them back"
            elif op == "drop":
                if self.grabbed is None:
                    raise ValueError("nothing grabbed")
                motion = self._grab_motion()
                if motion is None:
                    raise ValueError("the wand isn't seen: drop when it (and the reference) is in view")
                names = self.grabbed["names"]
                self.grabbed = None
                moved = self.project.transform_points(names, *motion, label="move with the wand")
                text = f"moved {', '.join(moved[:6])}{', ...' if len(moved) > 6 else ''} with the wand"
            elif op == "cancel":
                self.grabbed = None
                text = "the points stay where they were"
            else:
                raise ValueError("grab: start, drop or cancel")
            self._say(text, 4.0)
        return [text]

    # -- a derive tool fed by touches -------------------------------------------------------
    def touch_text(self) -> str:
        from ..project import DERIVE_TOOLS

        t = self.touch
        need = DERIVE_TOOLS[t["kind"]]
        n = len(t["names"])
        return (f"{n} of 4 touches (two per line)" if t["kind"] == "intersection"
                else f"{n} touch{'es' if n != 1 else ''} ({need} or more)")

    def touch_state(self) -> dict | None:
        """For the page: the tool being fed by touches, its touches, and whether it can
        make its point."""
        from ..project import DERIVE_TOOLS

        with self.lock:
            t = self.touch
            if t is None:
                return None
            n, need = len(t["names"]), DERIVE_TOOLS[t["kind"]]
            return {"kind": t["kind"], "names": list(t["names"]), "text": self.touch_text(),
                    "ready": n == 4 if t["kind"] == "intersection" else n >= need}

    def touch_tool(self, op: str, kind: str | None = None) -> list[str]:
        """Derive a point from touches that aren't kept: "start" (kind), then each capture
        (auto-capture or Add point) is a touch, "undo" drops the last, "make" makes the
        derived point (the touches leave the list), "cancel" drops them all."""
        from ..project import DERIVE_TOOLS

        p = self.project
        if p is None:
            raise ValueError("open a project first")
        with self.lock:
            if op == "start":
                if kind not in DERIVE_TOOLS or kind == "projection":
                    raise ValueError("touch for: " + ", ".join(k for k in DERIVE_TOOLS if k != "projection"))
                if self.touch is not None:
                    raise ValueError(f"touching for a {self.touch['kind']} already: make it or cancel")
                if self.camera_frame:
                    raise ValueError("touches need the reference board: Digitize measures from the camera now")
                self.touch = {"kind": kind, "names": [], "current": p.current}
                p.select(None)
                return [f"touching for a {kind}: touch the spots one by one"]
            t = self.touch
            if t is None:
                raise ValueError("no derive tool is being touched for")
            if op == "undo":
                if not t["names"]:
                    raise ValueError("no touch to drop")
                name = t["names"].pop()
                p.remove_point(name)
                return [f"dropped {name}"]
            if op == "cancel":
                if t["names"]:
                    p.remove_points(list(t["names"]))
                self.touch = None
                p.select(t["current"] if t["current"] in {q.name for q in p.points} else None)
                return [f"{t['kind']} cancelled"]
            if op == "make":
                made = p.derive(t["kind"], list(t["names"]), keep=False)
                self.touch = None
                p.select(t["current"] if t["current"] in {q.name for q in p.points} else None)
                rows = {r["name"]: r for r in p.table()}
                return [f"{n}: {rows[n]['confidence']['detail']}" for n in made]
        raise ValueError("touch: start, undo, make or cancel")

    def add_here(self) -> list[str]:
        """Add a new point where the wand's tip is now (no holding still needed). In a
        flicker it waits for the board / wand to be seen again (the gap's frames are then
        filled in), up to the gap limit."""
        until = time.perf_counter() + self.session.max_gap_s + 0.3
        while self.in_gap and time.perf_counter() < until:
            time.sleep(0.02)
        with self.lock:
            step = self.step
            if (step.sample is None and step.reason == "reference board not found" and not self.camera_frame
                    and self.project is not None and self.session.last_probe is not None):
                if self.touch is not None:
                    raise ValueError("touches for a derive tool need the reference board in view")
                return self._add_waiting()
            if step.sample is None:
                raise ValueError(digitize.MISSING.get(step.reason, step.reason or "the wand isn't in view"))
            point = self.session.capture_now()
            if point is None:
                raise ValueError("the wand isn't in view")
            p = self.project
            if p is not None:
                if self.touch is None:
                    p.select(p.add_point().name)  # always a new point (a touch makes its own)
                try:
                    self._to_project(point)
                except ValueError:
                    self.session.undo()
                    raise
            text = digitize.captured_text(point)
            self._say(text, 3.0)
            self.hub.log(text)
            self.hub.beep(1400, 70)
            digitize.save_points(self.session, self.points_csv, self.frames_csv)
            return [text]

    def _add_waiting(self) -> list[str]:
        """The board is out of view: keep the tip in camera coordinates, waiting to be
        joined when the board is back (the camera must not move meanwhile)."""
        from ..project import Capture

        poses = list(self.smooth_probe.poses) or [self.session.last_probe]
        tips = np.array([q.apply(self.session.tip_offset) for q in poses])
        xyz = tips.mean(axis=0)
        spread = float(np.sqrt(np.mean(np.sum((tips - xyz) ** 2, axis=1))))
        p = self.project
        name = p.add_point().name
        p.select(name)
        p.record(name, Capture([round(float(v), 4) for v in xyz], round(spread, 4), len(tips),
                               time.strftime("%Y-%m-%d %H:%M:%S"), self.src.label, self.probe_name, self.tip_text,
                               self.points_csv.name, self.session.reference.square_mm,
                               f"camera: {self.src.label}", pending=True))
        if self.wait_since is None:
            self.wait_since = (None if self.small is None else self.small.copy(), self.board_seen)
        text = (f"{name} saved in camera coordinates (the board isn't in view): don't move the camera; "
                "join it when the board is back")
        self._say(text, 6.0)
        self.hub.log(f"digitize: {text}")
        self.hub.beep(900, 120)
        return [text]

    def camera_check(self) -> tuple[str, bool]:
        """Has the camera moved since the first waiting point? The board's pose then and
        now (when it was seen just before), and how far the whole picture shifted."""
        parts, still = [], True
        snap, before = self.wait_since or (None, None)
        if before is not None and self.ref_s is not None:
            d = float(np.linalg.norm(self.ref_s.t - before.t))
            turn = float(np.degrees(np.arccos(np.clip((np.trace(before.R.T @ self.ref_s.R) - 1) / 2, -1, 1))))
            parts.append(f"board {d:.1f} mm / {turn:.2f} deg from before")
            still &= d <= STILL_MM and turn <= STILL_DEG
        if snap is not None and self.small is not None and snap.shape == self.small.shape:
            window = cv2.createHanningWindow((snap.shape[1], snap.shape[0]), cv2.CV_32F)
            (dx, dy), _ = cv2.phaseCorrelate(snap, self.small, window)
            shift = float(np.hypot(dx, dy)) * self.src.calib.image_size[0] / CHECK_WIDTH
            parts.append(f"picture shifted {shift:.1f} px")
            still &= shift <= STILL_PX
        if not parts:
            return "no record from when they were taken", True
        return ", ".join(parts), still

    def action(self, name: str) -> list[str]:
        if name == "add":
            return self.add_here()
        if name in ("join", "discard"):
            if self.project is None:
                raise ValueError("no project open")
            with self.lock:
                if name == "discard":
                    names = self.project.drop_waiting()
                    self.wait_since = None
                    text = f"discarded the waiting capture of {', '.join(names) or 'nothing'}"
                else:
                    if self.session.last_ref is None or self.ref_s is None:
                        raise ValueError("the board isn't in view yet: show it to join the waiting points")
                    check, _ = self.camera_check()
                    names = self.project.join_waiting(self.ref_s.R, self.ref_s.t)
                    self.wait_since = None
                    text = f"joined {', '.join(names)} with the board (camera check: {check})"
                self._say(text, 4.0)
            self.hub.log(f"digitize: {text}")
            return [text]
        if name == "learn":
            if self.learner is None:
                raise ValueError("learning new pieces needs the reference board (not 'measure from the camera')")
            with self.lock:
                self.learner_on = not self.learner_on
            return [f"learning new reference pieces {'on' if self.learner_on else 'off'}"]
        if name == "auto":
            with self.lock:
                self.session.auto_capture = not self.session.auto_capture
                on = self.session.auto_capture
            return [f"auto-capture {'on: holding still records a point' if on else 'off: only Add point records'}"]
        if name != "undo":
            return super().action(name)
        with self.lock:
            dropped = self.session.undo()
            if dropped is None:
                return ["no point to undo"]
            if self.project is not None and dropped.label:
                self.project.drop_last_capture(dropped.label)  # and capture it again next
            digitize.save_points(self.session, self.points_csv, self.frames_csv)
            self._say(f"removed {dropped.name} (point {dropped.number})", 2.5)
        self.hub.beep(500, 150)
        return [f"undo: removed {dropped.name}"]

    def finish(self, save: bool) -> list[str]:
        with self.lock:
            digitize.save_points(self.session, self.points_csv, self.frames_csv)
            lines = digitize.summary_lines(self.session, self.points_csv, self.frames_csv)
            if self.learned and self.map_file is not None and not save:
                lines.append(f"reference map {self.map_file.name} kept as learned (Stop: not adjusted; "
                             "Finish adjusts it from the views kept)")
            elif self.learned and self.map_file is not None:
                # Finish: measure the grown map properly, a bundle adjustment of the views kept.
                try:
                    lines += [""] + refmap.build_map(self.learner, self.map_file, self.src.label)
                except ValueError as e:
                    lines.append(f"reference map {self.map_file.name} kept as linked (not adjusted: {e})")
            return lines


HOLD_S = 0.5  # a pose missed for up to this long (a flicker) stays on the view where it was
CHECK_WIDTH = 320  # the small picture compared to tell whether the camera moved
STILL_MM, STILL_DEG, STILL_PX = 3.0, 0.5, 4.0  # moved less than this: the camera looks still
PHONE_CALIB_FPS = 15.0  # detections/s asked of the phone while calibrating (one lens)
FOCUS_SETTLE_S = 2.0  # the board steadily in view this long before the phone's focus locks


class CalibrateJob(Job):
    """Guided camera calibration (spt.guided): move the reference board around the
    view, holding still; views are captured automatically. Save writes
    output/calibrations/<camera>.calib.json (the old one moves to old/).

    A phone lens first focuses: its autofocus is unlocked, and once the board has
    been steadily in view for 2 s the focus is locked there; the calibration holds at
    that focus only (it is recorded in the file)."""

    name = "calibrate"
    title = "Calibrate camera"
    screen_layout = "calib"
    group = "Camera calibration"
    description = ("Do this first for each camera, and again after changing its focus or resolution: "
                   "move the reference board around the view, holding still now and then. Save writes "
                   "the camera's calibration file.")

    @classmethod
    def fields(cls) -> list[dict]:
        scenes = list_scenes()
        return [
            camera_field(any_camera=True),
            {"name": "scene", "label": "reference board", "type": "select", "default": "",
             "choices": board_choices(scenes)},
            {"name": "min_views", "label": "views needed", "type": "number", "default": 15, "step": 1},
            {"name": "coverage", "label": "coverage goal (0-1)", "type": "number", "default": 0.8, "step": 0.05},
            {"name": "max_rms", "label": "error goal (px)", "type": "number", "default": 0.6, "step": 0.05},
            {"name": "rational", "label": "lens model", "type": "select", "default": "no",
             "choices": [["no", "standard"], ["yes", "8-term (wide / ultrawide)"]]},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        self.src = pick_source(hub, o.get("camera"), any_camera=True)
        square = None
        scene_file = board_scene(hub, o.get("scene") or "")
        if scene_file:
            placed = Scene.load(scene_file).board("reference")
            square = placed.spec.square_mm if placed else None
            if placed is not None and placed.spec.bend_mm:
                raise ValueError("camera calibration needs a flat board: this board screen is curved "
                                 f"(radius {placed.spec.bend_mm:g} mm). Use a flat screen or a printed board")
        self.spec = REFERENCE.scaled(square)
        self.cfg = guided.GuideConfig(min_views=_num(o, "min_views", int), target_coverage=_num(o, "coverage"),
                                      max_rms=_num(o, "max_rms"), rational=o.get("rational") == "yes")
        live = self.src.live
        self.phone = self.src.phone
        self.cam_name = live.name if self.phone else self.src.label
        safe = guided.safe_name(self.cam_name)
        self.out = paths.calibration(safe)
        self.frames_dir = Path(f"captures/calib_live/{safe}_{time.strftime('%Y%m%d_%H%M%S')}")
        self.guide = None  # made at the first frame (needs the image size)
        self.size = None
        self.frames: list = []
        self.det, self.step = None, guided.Step("none")
        self.message, self.message_until, self.was_done = "", 0.0, False
        self.phase = "capture"
        if self.phone:
            live.link.set_detector(max_fps=PHONE_CALIB_FPS)
            if live.focus_d is not None:  # has autofocus: focus on the board first
                live.link.unlock_focus()
                self.phase, self.seen_since = "focus", None
        hub.log(f"calibrate: {self.src.label}, {self.spec.name} board square {self.spec.square_mm:g} mm; "
                f"Save writes {self.out}" + (" (the current one moves to old/)" if self.out.exists() else ""))

    def _focus(self, det) -> None:
        """Phone: lock the focus once the board has been steadily in view."""
        live = self.src.live
        if self.phase == "focus":
            now = time.monotonic()
            if det is not None and len(det) >= 6:
                if self.seen_since is None:
                    self.seen_since = now
                if now - self.seen_since >= FOCUS_SETTLE_S:
                    live.link.lock_focus()
                    self.phase, self.lock_asked = "locking", now
            else:
                self.seen_since = None
        elif self.phase == "locking" and live.focus_locked:
            d = live.focus_d
            self.hub.log("calibrate: focus locked at " + (f"{d:.3f} D ({1 / d:.2f} m)" if d else "infinity"))
            self.phase = "capture"

    def process(self, source, number: int, data) -> None:
        if source.key != self.src.key:
            return
        with self.lock:
            if self.guide is None:
                self.size = tuple(data.size) if self.phone else (data.shape[1], data.shape[0])
                cfg = self.cfg.for_stream(self.size[0], PHONE_CALIB_FPS) if self.phone else self.cfg
                self.guide = guided.GuidedCalibrator(self.spec, self.size, cfg)
            det = self.guide.detector.detect(data)
            self.det = det
            if self.phase != "capture":
                self._focus(det)
                return
            step = self.guide.update(det, time.perf_counter())
            self.step = step
            if step.state == "captured":
                self.frames.append(det if self.phone else data.copy())
                self.hub.beep(1400, 70)
            elif step.state == "rejected":
                self.hub.beep(400, 200)
            if step.message and step.state in ("captured", "rejected", "duplicate"):
                self.message, self.message_until = step.message, time.perf_counter() + 1.5
            if self.guide.done() and not self.was_done:
                self.hub.beep(1800, 300)
                self.was_done = True

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key != self.src.key or self.guide is None:
            return
        with self.lock:
            guided.draw_guide(view, self.guide, self.det, self.step, scale)

    def state(self) -> dict:
        with self.lock:
            g = self.guide
            if self.phase == "focus":
                hint = (f"hold the board in view at your working distance: the focus locks after "
                        f"{FOCUS_SETTLE_S:g} s steady")
            elif self.phase == "locking":
                hint = "locking the focus..."
            elif g is None:
                hint = "waiting for frames"
            else:
                now = self.message if time.perf_counter() < self.message_until else ""
                hint = now or g.hint()
            numbers = {}
            if g is not None:
                rms = "-" if g.rms is None else f"{g.rms:.2f} px (goal {g.cfg.max_rms:g})"
                tx, ty = g.tilt_range
                numbers = {"views": f"{len(g.views)} / {g.cfg.min_views}",
                           "coverage": f"{g.coverage:.0%} (goal {g.cfg.target_coverage:.0%})",
                           "tilt": f"L/R {tx:.0f}, F/B {ty:.0f} deg (need {g.cfg.min_tilt_deg:.0f})",
                           "error": rms}
            if self.phone:
                d = self.src.live.focus_d
                numbers["focus"] = {"focus": "focusing on the board", "locking": "locking"}.get(
                    self.phase, "locked" + (f" at {d:.3f} D" if d else ""))
            done = g is not None and g.done()
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers, "done": done}

    def finish(self, save: bool) -> list[str]:
        live = self.src.live
        if not save:
            self._restore_phone(keep_focus=False)
            return ["cancelled, nothing saved"]
        with self.lock:
            if self.guide is None:
                raise ValueError("no frames yet")
            lines = guided.save_guided(self.guide, self.frames, self.size, self.out, self.frames_dir,
                                       guided.calibration_camera(live, self.cam_name, self.size, self.phone),
                                       self.phone)
        # The open camera measures with its new calibration from now on.
        self.src.calib = CameraCalibration.load(self.out)
        self.src.calib_path = str(self.out)
        lines.append(f"{self.src.label} now uses the new calibration")
        self._restore_phone(keep_focus=True)
        return lines

    def _restore_phone(self, keep_focus: bool) -> None:
        if not self.phone:
            return
        live = self.src.live
        try:
            live.link.set_detector(max_fps=live.max_fps)
            old = self.src.calib.camera.get("focus_d") if self.src.calib is not None else None
            if not keep_focus and old is not None:  # back to the focus its calibration holds at
                live.link.set_focus(live.lens, float(old))
        except Exception as e:  # noqa: BLE001 - the phone may be gone
            self.hub.log(f"calibrate: restoring the phone: {e}")


SCREEN_STATES = {"placed": "captured", "sweeping": "holding", "dropped": "rejected", "rejected": "rejected",
                 "same": "duplicate", "holding": "holding", "none": "none", "few": "few"}


class CalibrateScreenJob(Job):
    """Camera calibration from the board screen (spt.screencal): the camera stays
    still on a stand; the screen is put down at several placements around its view
    (tilted, nearer, farther), and at each the screen steps the board across itself.
    No shake and no blur; a small screen covers the view section by section."""

    name = "calibrate-screen"
    title = "Calibrate on screen"
    clock = staticmethod(time.perf_counter)  # frame times (tests tick it)
    group = "Camera calibration"
    description = ("Calibrate with the camera on a stand: put the board screen down in its view, tilted, "
                   "and hold it still; the board steps across the screen. Then the next placement, until "
                   "the whole view is covered. Save writes the camera's calibration file.")

    @classmethod
    def fields(cls) -> list[dict]:
        return [
            camera_field(any_camera=True),
            {"name": "min_placements", "label": "placements needed", "type": "number", "default": 6, "step": 1},
            {"name": "coverage", "label": "coverage goal (0-1)", "type": "number", "default": 0.7, "step": 0.05},
            {"name": "max_rms", "label": "error goal (px)", "type": "number", "default": 0.6, "step": 0.05},
            {"name": "rational", "label": "lens model", "type": "select", "default": "no",
             "choices": [["no", "standard"], ["yes", "8-term (wide / ultrawide)"]]},
        ]

    def start(self, hub) -> None:
        from .. import screencal
        from ..display import list_monitors

        super().start(hub)
        o = self.options
        self.src = pick_source(hub, o.get("camera"), any_camera=True)
        if self.src.phone:
            raise ValueError("Calibrate on screen is for webcams for now: calibrate the phone with Calibrate camera")
        self.screen = getattr(hub, "board_screen", None)
        shown = self.screen.state() if self.screen is not None else None
        if not shown:
            raise ValueError("show the board screen first (its monitor and pixel pitch): the job then draws on it")
        mon = {m.index: m for m in list_monitors()}.get(shown["monitor"])
        if mon is None:
            raise ValueError(f"no monitor {shown['monitor']}")
        if shown.get("curve_mm"):
            raise ValueError(f"camera calibration needs a flat screen: monitor {shown['monitor']} is curved "
                             f"(radius {shown['curve_mm']:g} mm)")
        self.before = {k: shown[k] for k in ("monitor", "layout", "pitch_mm")}
        self.mon_size, self.pitch = (mon.width, mon.height), float(shown["pitch_mm"])
        self.cfg = screencal.ScreenCalConfig(min_placements=_num(o, "min_placements", int),
                                             target_coverage=_num(o, "coverage"), max_rms=_num(o, "max_rms"),
                                             rational=o.get("rational") == "yes")
        self.cam_name = self.src.label
        safe = guided.safe_name(self.cam_name)
        self.out = paths.calibration(safe)
        self.obs_dir = Path(f"captures/calib_screen/{safe}_{time.strftime('%Y%m%d_%H%M%S')}")
        self.cal = None  # made at the first frame (needs the image size)
        self.on_screen = None
        self.step = screencal.ScreenStep("none")
        self.message, self.message_until, self.was_done = "", 0.0, False
        hub.log(f"calibrate on screen: {self.src.label}, screen {mon.width} x {mon.height} px at "
                f"{self.pitch:g} mm on monitor {shown['monitor']}; Save writes {self.out}"
                + (" (the current one moves to old/)" if self.out.exists() else ""))

    def process(self, source, number: int, data) -> None:
        from .. import screencal

        if source.key != self.src.key:
            return
        with self.lock:
            if self.cal is None:
                size = tuple(data.size) if hasattr(data, "boards") else (data.shape[1], data.shape[0])
                self.cal = screencal.ScreenCalibrator(*self.mon_size, self.pitch, size, self.cfg)
            now = self.clock()
            if self.cal.want != self.on_screen:
                self.screen.show_image(self.cal.image(self.cal.want))
                self.on_screen = self.cal.want
                self.cal.shown(now)
            step = self.cal.update(data, now)
            self.step = step
            if step.state == "placed":
                self.hub.beep(1400, 120)
            elif step.state in ("dropped", "rejected"):
                self.hub.beep(400, 250)
            elif step.state == "sweeping" and self.cal.want == 0 and self.cal.shown_at is None:
                self.hub.beep(1000, 60)  # the sweep starts
            if step.state in ("placed", "dropped", "rejected"):
                self.message, self.message_until = step.message, time.perf_counter() + 3.0
                self.hub.log(f"calibrate on screen: {step.message}"
                             + (f" (error {self.cal.rms:.2f} px)" if step.state == "placed" and self.cal.rms else ""))
            if self.cal.done() and not self.was_done:
                self.hub.beep(1800, 300)
                self.was_done = True

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key != self.src.key or self.cal is None:
            return
        with self.lock:
            st = guided.Step(SCREEN_STATES.get(self.step.state, "none"), self.step.still)
            guided.draw_guide(view, self.cal, self.cal.last_det, st, scale)

    def state(self) -> dict:
        with self.lock:
            c = self.cal
            if c is None:
                return {"name": self.name, "title": self.title, "hint": "waiting for frames", "numbers": {}}
            if self.step.state == "sweeping":
                hint = "keep the screen still: the board steps across it (" + self.step.message + ")"
            elif time.perf_counter() < self.message_until:
                hint = self.message
            elif self.step.state in ("moving", "holding", "none", "few", "same"):
                hint = self.step.message + (" - next: " + c.hint() if self.step.state in ("moving", "same") else "")
            else:
                hint = c.hint()
            tx, ty = c.tilt_range
            numbers = {"placements": f"{len(c.placements)} / {c.cfg.min_placements}",
                       "coverage": f"{c.coverage:.0%} (goal {c.cfg.target_coverage:.0%})",
                       "tilt": f"L/R {tx:.0f}, F/B {ty:.0f} deg (need {c.cfg.min_tilt_deg:.0f})",
                       "error": "-" if c.rms is None else f"{c.rms:.2f} px (goal {c.cfg.max_rms:g})"}
            if c.calibration is not None:
                numbers["focal length"] = (f"{c.calibration.camera_matrix[0, 0]:.0f} px "
                                           f"(+/- {c.calibration.std_intrinsics.get('fx', 0):.1f})")
            done = c.done()
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers, "done": done}

    def finish(self, save: bool) -> list[str]:
        from .. import screencal

        self._restore_screen()
        if not save:
            return ["cancelled, nothing saved"]
        with self.lock:
            if self.cal is None:
                raise ValueError("no frames yet")
            lines = screencal.save_screen_calibration(
                self.cal, self.out, self.obs_dir,
                guided.calibration_camera(self.src.live, self.cam_name, self.cal.image_size, False))
        self.src.calib = CameraCalibration.load(self.out)
        self.src.calib_path = str(self.out)
        lines.append(f"{self.src.label} now uses the new calibration")
        return lines

    def _restore_screen(self) -> None:
        """The board screen back to the layout it showed before."""
        b = self.before
        try:
            if b["layout"] in LAYOUTS:
                self.screen.show(b["monitor"], b["layout"], b["pitch_mm"])
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"calibrate on screen: restoring the board screen: {e}")


MEASURE_COLORS = {"captured": (0, 220, 0), "collecting": (0, 220, 255), "none": (0, 0, 200), "move": (255, 160, 0)}
MEASURE_HINTS = {"none": "show both boards to the camera(s)", "moving": "hold still to capture",
                 "collecting": "hold still...", "move": "move or turn the screen for the next capture"}


class MeasureJob(Job):
    """Measurement test against the exact truth of the board screen's `measure` layout
    (like measure-live, or measure-multi with several cameras): the target corner in
    the reference frame, fused over every open calibrated camera. A frame group is
    taken when every camera has a new frame; holding still collects a capture."""

    name = "measure"
    title = "Measure (test)"
    group = "Wand calibration"  # the check after Map probe and Pivot
    screen_layout = "measure"
    description = ("Accuracy test: measures the board screen's target corner and compares it with "
                   "the exact truth of the 'measure' layout.")

    @classmethod
    def fields(cls) -> list[dict]:
        scenes = [[str(p), f"board screen: {p.stem.removeprefix('scene_')} layout"] for p in list_scenes()]
        return [
            {"name": "scene", "label": "board screen scene", "type": "select", "default": "",
             "choices": [["", "automatic: what the board screen shows"]] + scenes},
            {"name": "frames", "label": "frames per capture", "type": "number", "default": "", "step": 1,
             "placeholder": "15 (one camera), 8 (several)"},
            {"name": "weighting", "label": "fusion weighting", "type": "select", "default": "cov",
             "choices": [["cov", "uncertainty (cov)"], ["fx2", "focal length squared"], ["equal", "equal"]]},
            {"name": "floor_mm", "label": "error floor (mm)", "type": "number", "default": 0.25, "step": 0.05},
            {"name": "max_rms", "label": "max fit error (px)", "type": "number", "default": 1.0, "step": 0.1},
        ]

    def start(self, hub) -> None:
        super().start(hub)
        o = self.options
        scene_file = board_scene(hub, o.get("scene") or "")
        if not scene_file and Path(paths.scene("measure")).exists():
            scene_file = str(paths.scene("measure"))  # the last measure layout shown
        if not scene_file:
            raise ValueError("show the measure layout on the board screen first (it is the truth measured against)")
        self.scene = Scene.load(scene_file)
        ref_b, tgt_b = self.scene.board("reference"), self.scene.board("target")
        if ref_b is None or tgt_b is None:
            raise ValueError("the scene must show both boards (layout measure)")
        sources = [s for s in hub.sources.values() if s.calib is not None]
        if not sources:
            raise ValueError("open a calibrated camera first (pick a calibration, then Open)")
        for s in sources:  # the phone reports its stream size, a webcam its frame size
            if s.size != (0, 0) and tuple(s.size) != tuple(s.calib.image_size) and not s.phone:
                raise ValueError(f"{s.label} gives {s.size[0]}x{s.size[1]}, its calibration is for "
                                 f"{s.calib.image_size[0]}x{s.calib.image_size[1]}")
        self.keys = [s.key for s in sources]
        self.labels = {s.key: s.label for s in sources}
        frames = _num(o, "frames", int) if o.get("frames") not in (None, "") else (15 if len(sources) == 1 else 8)
        self.weighting = o.get("weighting") or "cov"
        measurers = {s.key: PointMeasurer(s.calib, ref_b.spec, tgt_b.spec, max_rms_px=_num(o, "max_rms"))
                     for s in sources}
        self.fused = multi.FusedMeasurer(measurers, anchor=self.keys, weighting=self.weighting,
                                         floor_mm=_num(o, "floor_mm"))
        self.truth = self.scene.truth()
        self.session = live_measure.LiveMeasureSession(self.fused, self.truth, frames_per_capture=frames)
        self.latest: dict = {}
        self.fresh: set = set()
        self.groups = 0
        self.step = live_measure.LiveStep("none")
        self.message, self.message_until = "", 0.0
        stamp = time.strftime("%Y%m%d_%H%M%S")
        kind = "measure_live" if len(sources) == 1 else "measure_multi"
        self.csv_path = paths.measurement(kind, f"{kind}_{stamp}.csv")
        hub.log(f"measure: {' + '.join(self.labels.values())}, truth {self.scene.known_mm():.2f} mm, "
                f"{frames} frames per capture" + (f", weighting {self.weighting}" if len(sources) > 1 else ""))

    def process(self, source, number: int, data) -> None:
        if source.key not in self.labels:
            return
        with self.lock:
            self.latest[source.key] = data
            self.fresh.add(source.key)
            if len(self.fresh) < len(self.keys):  # wait for every camera's next frame
                return
            self.fresh.clear()
            self.groups += 1
            step = self.session.update(f"g{self.groups}", dict(self.latest))
            self.step = step
            if step.state == "captured":
                c = step.capture
                parts = [f"{'fused ' if len(self.keys) > 1 else ''}{np.linalg.norm(c.mean - self.truth):.2f}"]
                if len(self.keys) > 1:
                    for k in self.keys:
                        pts = [r.points[k] for r in c.results if k in r.points]
                        if pts:
                            parts.append(f"{self.labels[k]} {np.linalg.norm(np.mean(pts, axis=0) - self.truth):.2f}")
                text = f"capture {c.number}: error mm " + "  ".join(parts)
                self.message, self.message_until = text, time.perf_counter() + 3.0
                self.hub.log(text)
                self.hub.beep(1400, 70)

    def draw(self, source, view: np.ndarray, scale: float) -> None:
        if source.key not in self.labels:
            return
        with self.lock:
            dets, step = self.fused.measurers[source.key].last_detections, self.step
        h, w = view.shape[:2]
        dot = max(2, w // 480)
        for det, color in zip(dets, ((0, 255, 0), (255, 200, 0))):
            if det is not None:
                for x, y in det.corners:
                    cv2.circle(view, (round(x * scale), round(y * scale)), dot, color, -1, cv2.LINE_AA)
        color = MEASURE_COLORS.get(step.state)
        if color:
            thick = max(4, w // 100)
            cv2.rectangle(view, (0, 0), (w - 1, h - 1), color, thick)
            if step.state == "collecting":
                cv2.rectangle(view, (0, h - thick * 2), (round(w * step.progress), h), color, -1)

    def state(self) -> dict:
        with self.lock:
            step, truth = self.step, self.truth
            hint = self.message if time.perf_counter() < self.message_until else MEASURE_HINTS.get(step.state, "")
            missing = [self.labels[k] for k in self.keys if k not in self.fresh] if self.fresh else []
            if step.state == "none" and missing and len(self.keys) > 1:
                hint = f"waiting for {', '.join(missing)}"
            numbers = {}
            r = step.result
            if r is not None:
                e = r.point - truth
                numbers["this frame"] = (f"error {np.linalg.norm(e):.2f} mm (x {e[0]:+.2f} y {e[1]:+.2f} z {e[2]:+.2f}), "
                                         f"camera {r.camera_distance_mm:.0f} mm away")
                if len(self.keys) > 1:
                    for k, pt in r.points.items():
                        numbers[self.labels[k]] = f"{np.linalg.norm(pt - truth):.2f} mm ({r.rms_px[k]:.2f} px)"
                    for k, why in r.reasons.items():
                        numbers[self.labels[k]] = f"no result: {why}"
            else:
                numbers["this frame"] = step.reason or "-"
            st = self.session.stats()
            numbers["captures"] = f"{st['captures']}, frames {st['frames']}"
            if "capture_rms" in st:
                numbers["capture error RMS"] = (f"{st['capture_rms']:.2f} mm, mean of captures "
                                                f"{np.linalg.norm(st['all_mean_error']):.2f} mm")
        return {"name": self.name, "title": self.title, "hint": hint, "numbers": numbers,
                "done": st["captures"] >= 5}

    def finish(self, save: bool) -> list[str]:
        if not save:
            return ["cancelled, nothing saved"]
        with self.lock:
            multi.write_frames_csv(self.session, self.truth, self.csv_path)
            lines = live_measure.summary_lines(self.session, self.scene.known_mm())
            if len(self.keys) > 1 and self.session.captures:
                title = (f"Per camera ({len(self.session.captures)} captures of "
                         f"{self.session.frames_per_capture} frame groups, weighting '{self.weighting}')")
                lines += [""] + multi.summary_lines(self.session.captures, self.truth, self.keys, self.labels,
                                                    self.fused.weights, self.weighting, title)
        lines.append(f"wrote {self.csv_path}")
        return lines


# In the order the page lists them (by group, in the order they are done).
JOBS = {j.name: j for j in (CalibrateJob, CalibrateScreenJob, MapProbeJob, PivotJob, MapReferenceJob, PreviewJob, DigitizeJob,
                             MeasureJob)}
