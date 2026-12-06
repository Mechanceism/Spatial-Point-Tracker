"""The touch probe: its markers, its tip, and the files that describe them.

Two kinds of probe:

- a **board probe** (``*.probe.json``): a ChArUco board, e.g. shown on a phone screen.
  Probe frame = the board's frame (mm): origin at the board's top-left outer corner,
  x right, y down (towards the bottom of the phone), z into the board (behind the
  screen). The file holds the board (with its true square size), how it sits on a
  screen if it is shown on one, and the tip.
- a **map probe** (``*.map.json`` from ``map-probe``): a printed prism whose measured
  marker layout is a marker map (spt.markermap). Probe frame = the prism design's
  frame: origin at the prism centre, z up the axis away from the tip, x through face 0.
  The tip lives in the map file's ``extras["tip"]``.

The tip is a point in the probe frame; pivot calibration measures it. For a ball tip
it is the ball centre. :class:`ProbeTracker` finds either kind in a frame.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .boards import PROBE, BoardSpec, render_raster
from .detect import BoardDetector, Detection
from .markermap import MarkerDetector, MarkerMap, locate, observe_markers
from .pose import MIN_POSE_CORNERS, Pose, estimate_pose

FORMAT = 1


@dataclass
class Tip:
    kind: str = "sharp"  # "sharp" or "ball"
    radius_mm: float = 0.0  # ball radius; the tip point is the ball centre
    offset: list[float] | None = None  # tip in the probe frame (mm); None until calibrated
    guess: list[float] | None = None  # rough hand-measured position, for sanity checks
    rms_mm: float | None = None  # pivot calibration residual
    samples: int = 0


@dataclass
class ProbeSpec:
    name: str
    board: BoardSpec
    tip: Tip = field(default_factory=Tip)
    screen: dict = field(default_factory=dict)  # width_px, height_px, square_px, origin_px, pitch_mm

    def to_json(self) -> dict:
        b = self.board
        return {
            "format": FORMAT,
            "name": self.name,
            "board": {"squares_x": b.squares_x, "squares_y": b.squares_y, "square_mm": b.square_mm,
                      "marker_mm": b.marker_mm, "first_id": b.first_id},
            "screen": self.screen,
            "tip": self.tip.__dict__,
        }

    @classmethod
    def from_json(cls, data: dict) -> "ProbeSpec":
        if data.get("format") != FORMAT:
            raise ValueError(f"unsupported probe format: {data.get('format')}")
        b = data["board"]
        board = BoardSpec("probe", b["squares_x"], b["squares_y"], b["square_mm"], b["marker_mm"], b["first_id"])
        return cls(data["name"], board, Tip(**data.get("tip", {})), data.get("screen", {}))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=2))

    @classmethod
    def load(cls, path: str | Path) -> "ProbeSpec":
        return cls.from_json(json.loads(Path(path).read_text()))

    @property
    def phone_boards(self) -> list[BoardSpec]:
        """Boards the phone app must detect for this probe."""
        return [self.board]

    def with_square_mm(self, square_mm: float) -> "ProbeSpec":
        """The probe with a corrected square size.

        A calibrated tip offset is rescaled too. Every distance derived from images of
        the board is in units of its assumed square size, so a pivot calibration done
        with the old size gives a tip offset that is off by exactly the same factor.
        """
        k = square_mm / self.board.square_mm
        tip = Tip(**self.tip.__dict__)
        if tip.offset is not None:
            tip.offset = [round(v * k, 4) for v in tip.offset]
            if tip.rms_mm is not None:
                tip.rms_mm = round(tip.rms_mm * k, 4)
        spec = ProbeSpec(self.name, self.board.scaled(square_mm), tip, dict(self.screen))
        if spec.screen:
            spec.screen["pitch_mm"] = square_mm / spec.screen["square_px"]
        return spec


def screen_probe(name: str, width_px: int, height_px: int, pitch_mm: float,
                 square_px: int | None = None, margin_px: int = 40) -> ProbeSpec:
    """A probe whose board is shown on a phone screen (portrait), as large as fits."""
    sx, sy = PROBE.squares_x, PROBE.squares_y
    if square_px is None:
        square_px = min((width_px - 2 * margin_px) // sx, (height_px - 2 * margin_px) // sy)
    origin = ((width_px - square_px * sx) // 2, (height_px - square_px * sy) // 2)
    board = PROBE.scaled(square_px * pitch_mm)
    return ProbeSpec(name, board, screen={
        "width_px": width_px, "height_px": height_px, "square_px": square_px,
        "origin_px": list(origin), "pitch_mm": pitch_mm,
    })


def screen_image(probe: ProbeSpec) -> np.ndarray:
    """The full-screen image to show on the phone: board centred on white, plus a
    small label below it saying what to measure."""
    s = probe.screen
    img = np.full((s["height_px"], s["width_px"]), 255, dtype=np.uint8)
    raster = render_raster(probe.board, px_per_mm=s["square_px"] / probe.board.square_mm)
    x, y = s["origin_px"]
    img[y:y + raster.shape[0], x:x + raster.shape[1]] = raster
    sq = s["square_px"]
    below = y + raster.shape[0]
    lines = [
        f"SPT probe board, IDs {probe.board.ids[0]}-{probe.board.ids[-1]}",
        f"measure inner corners: {probe.board.squares_y - 2} squares down,",
        f"{probe.board.squares_x - 2} squares across ({sq} px each)",
    ]
    for i, text in enumerate(lines):
        cv2.putText(img, text, (x, below + 45 + 36 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 120, 2, cv2.LINE_AA)
    return img


@dataclass
class MapProbe:
    """A printed probe tracked by its measured marker map; the tip is stored in the
    map file (``extras["tip"]``), so one file describes the whole probe."""

    name: str
    map: MarkerMap
    tip: Tip = field(default_factory=Tip)

    @property
    def phone_boards(self) -> list[BoardSpec]:
        return []  # the phone sends every marker it sees anyway

    @property
    def marker_ids(self) -> set[int]:
        return {int(k[1:]) for k, e in self.map.elements.items() if e.kind == "marker"}

    @classmethod
    def from_map(cls, mmap: MarkerMap) -> "MapProbe":
        tip = mmap.extras.get("tip")
        if tip is not None:
            return cls(mmap.name, mmap, Tip(**tip))
        nominal = mmap.extras.get("nominal_tip")
        return cls(mmap.name, mmap, Tip(guess=None if nominal is None else list(nominal)))

    def save(self, path: str | Path) -> None:
        self.map.extras["tip"] = dict(self.tip.__dict__)
        self.map.save(path)


AnyProbe = ProbeSpec | MapProbe


def load_probe(path: str | Path) -> AnyProbe:
    """A board probe (``*.probe.json``) or a map probe (``*.map.json``)."""
    data = json.loads(Path(path).read_text())
    if "elements" in data:
        return MapProbe.from_map(MarkerMap.load(path))
    return ProbeSpec.from_json(data)


WAND_COLOR = (0, 255, 0)  # BGR green: the wand's markers, in every job
REFERENCE_COLOR = (255, 120, 0)  # BGR blue: the reference board


def draw_detection(image: np.ndarray, det, color: tuple, scale: float = 1.0) -> None:
    """Draw a detection on a picture (in place; `scale` = picture pixels per camera
    pixel): each marker of a marker map outlined with its ID, a board's corners as dots."""
    if det is None:
        return
    w = image.shape[1]
    dot = max(3, w // 320)
    if isinstance(det, Detection):
        for x, y in np.asarray(det.corners, float).reshape(-1, 2):
            cv2.circle(image, (round(x * scale), round(y * scale)), dot, color, -1, cv2.LINE_AA)
        return
    thick = max(2, w // 480)
    for mid, c in det.items():
        pts = np.round(np.asarray(c, float).reshape(4, 2) * scale).astype(np.int32)
        cv2.polylines(image, [pts], True, color, thick, cv2.LINE_AA)
        cv2.circle(image, tuple(int(v) for v in pts[0]), dot, color, -1, cv2.LINE_AA)  # the marker's first corner
        centre = pts.mean(axis=0)
        cv2.putText(image, str(mid), (round(centre[0]) - 8, round(centre[1]) + 6), cv2.FONT_HERSHEY_SIMPLEX,
                    max(0.5, w / 1600), color, max(1, thick // 2 + 1), cv2.LINE_AA)


class ProbeTracker:
    """Finds a probe in a frame: a grayscale image, or the phone's own detections
    (spt.detect.Observed). ``detect`` then ``pose``; ``pixels`` for drawing and
    ``raw`` for the saved observations."""

    def __init__(self, probe: AnyProbe):
        self.probe = probe
        if isinstance(probe, MapProbe):
            self._markers = MarkerDetector()
            self._ids = probe.marker_ids
            self._board = None
        else:
            self._board = BoardDetector(probe.board)

    def detect(self, gray, markers: dict | None = None) -> Detection | dict[int, np.ndarray] | None:
        """``markers``: the frame's markers if already detected (a map probe uses them)."""
        if self._board is not None:
            return self._board.detect(gray)
        found = self._markers.detect(gray) if markers is None else markers
        found = {i: c for i, c in found.items() if i in self._ids}
        return found or None

    def pose(self, det, calib, min_points: int = MIN_POSE_CORNERS) -> Pose | None:
        """Probe -> camera pose. ``min_points``: ChArUco corners for a board, marker
        corners (4 per marker) for a map."""
        if det is None:
            return None
        if self._board is not None:
            return estimate_pose(self._board, det, calib, min_corners=min_points)
        return locate(self.probe.map, observe_markers(det), calib, min_points=min_points)

    @staticmethod
    def pixels(det) -> np.ndarray:
        if det is None:
            return np.zeros((0, 2))
        if isinstance(det, Detection):
            return np.asarray(det.corners, float).reshape(-1, 2)
        return np.vstack([np.asarray(c, float).reshape(4, 2) for c in det.values()])

    @staticmethod
    def raw(det) -> dict:
        """The detection as JSON-able raw observations."""
        if det is None:
            return {}
        if isinstance(det, Detection):
            return {"ids": np.asarray(det.ids).tolist(), "corners": np.round(det.corners, 3).tolist()}
        return {"markers": {str(i): np.round(c, 3).tolist() for i, c in det.items()}}
