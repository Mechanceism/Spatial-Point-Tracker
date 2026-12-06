"""Showing boards on a monitor instead of printing them.

A flat screen is flatter than paper on a backing, and its pixel grid is exact. With
both boards on one screen the target's true position in the reference frame is known
from pixel positions alone ("truth"). An error in the assumed pixel pitch scales the
boards and the truth together, so it cancels out of the accuracy test.
"""

from __future__ import annotations

import ctypes
import json
import math
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import cv2
import numpy as np

from .boards import BOARDS, REFERENCE, TARGET, BoardSpec, render_raster

LAYOUTS = ("measure", "calib", "reference", "target", "touch")
FORMAT = 1


@dataclass
class Monitor:
    index: int  # n of \\.\DISPLAYn
    name: str
    x: int
    y: int
    width: int
    height: int
    primary: bool


def set_dpi_aware() -> None:
    """Work in physical pixels, so Windows display scaling can't resize the boards."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def list_monitors() -> list[Monitor]:
    if sys.platform != "win32":
        raise RuntimeError("monitor listing is only implemented on Windows")
    from ctypes import wintypes

    set_dpi_aware()

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    monitors: list[Monitor] = []
    proc_type = ctypes.WINFUNCTYPE(
        ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )

    def callback(hmon, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        r = info.rcMonitor
        digits = re.findall(r"\d+", info.szDevice)
        monitors.append(Monitor(
            int(digits[-1]) if digits else len(monitors) + 1, info.szDevice,
            r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1),
        ))
        return 1

    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc_type(callback), 0)
    return sorted(monitors, key=lambda m: m.index)


def pitch_from_diagonal(diagonal_in: float, width_px: int, height_px: int) -> float:
    return diagonal_in * 25.4 / math.hypot(width_px, height_px)


@dataclass
class PlacedBoard:
    spec: BoardSpec  # square_mm = square_px * pitch
    square_px: int
    origin_px: tuple[int, int]  # top-left outer corner of the pattern on screen


@dataclass
class Scene:
    width_px: int
    height_px: int
    pitch_mm: float
    layout: str
    boards: list[PlacedBoard]
    monitor: str = ""
    # Touch targets: name -> (x, y) screen position in pixel-edge coordinates (the
    # point between pixels), so the crosshair centre is exact.
    targets: dict[str, tuple[int, int]] = field(default_factory=dict)
    # A curved monitor's radius (mm; 0: flat): the boards are bent with it (their specs'
    # bend_mm) and placed on the cylinder.
    curve_mm: float = 0.0

    def board(self, name: str) -> PlacedBoard | None:
        return next((b for b in self.boards if b.spec.name == name), None)

    # -- where things are: the screen's frame -----------------------------------------------
    # x along the screen (mm, from its centre column, as the chord for a curved screen),
    # y down from the top row, z into the screen; a curved screen's edges come forward
    # (negative z).
    def scene_point(self, u: float, v: float) -> np.ndarray:
        """The screen point at pixel-edge position (u, v)."""
        s = (u - self.width_px / 2.0) * self.pitch_mm
        r = self.curve_mm
        if not r:
            return np.array([s, v * self.pitch_mm, 0.0])
        return np.array([r * np.sin(s / r), v * self.pitch_mm, -r * (1.0 - np.cos(s / r))])

    def board_frame(self, b: PlacedBoard) -> tuple[np.ndarray, np.ndarray]:
        """(R, o): a board's frame in the screen's frame, X_screen = R X_board + o (its
        frame touches the screen at its centre column)."""
        w = b.spec.size_mm[0]
        u_c = b.origin_px[0] + b.square_px * b.spec.squares_x / 2.0
        phi = (u_c - self.width_px / 2.0) * self.pitch_mm / self.curve_mm if self.curve_mm else 0.0
        c, s = np.cos(phi), np.sin(phi)
        R = np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])
        centre = self.scene_point(u_c, b.origin_px[1])
        return R, centre - R @ np.array([w / 2.0, 0.0, 0.0])

    def in_board(self, name: str, xyz: np.ndarray) -> np.ndarray:
        """A screen-frame point in a board's frame."""
        R, o = self.board_frame(self.board(name))
        return R.T @ (np.asarray(xyz, float) - o)

    def image(self) -> np.ndarray:
        img = np.full((self.height_px, self.width_px), 255, dtype=np.uint8)
        for b in self.boards:
            raster = render_raster(b.spec, px_per_mm=b.square_px / b.spec.square_mm)
            x, y = b.origin_px
            img[y:y + raster.shape[0], x:x + raster.shape[1]] = raster
        for name, (x, y) in self.targets.items():
            arm, gap = 45, 6
            # 2 px lines centred on the pixel edge at (x, y), with a small gap so the
            # exact centre stays visible.
            img[y - 1:y + 1, x - arm:x - gap] = 0
            img[y - 1:y + 1, x + gap:x + arm] = 0
            img[y - arm:y - gap, x - 1:x + 1] = 0
            img[y + gap:y + arm, x - 1:x + 1] = 0
            cv2.circle(img, (x, y), 28, 0, 2, cv2.LINE_AA)
            cv2.putText(img, name, (x + 32, y - 32), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2, cv2.LINE_AA)
        return img

    def target_points(self) -> dict[str, np.ndarray]:
        """Touch targets in the reference-board frame (mm). They lie on the pixel
        plane (z = 0); a tip touching the cover glass sits slightly in front of it
        (negative z)."""
        if self.board("reference") is None:
            return {}
        return {name: self.in_board("reference", self.scene_point(x, y)) for name, (x, y) in self.targets.items()}

    def truth(self, ref_corner: int = 0, tgt_corner: int = 0) -> np.ndarray | None:
        """Target corner in the reference-board frame (mm), if both are on this screen.

        On a flat screen the reference frame is the screen shifted to the reference
        board's origin (z 0 for everything on it); on a curved one each board's frame is
        turned with the screen where it is.
        """
        ref, tgt = self.board("reference"), self.board("target")
        if ref is None or tgt is None:
            return None
        R, o = self.board_frame(tgt)
        return self.in_board("reference", R @ tgt.spec.corner_xyz(tgt_corner) + o)

    def known_mm(self, ref_corner: int = 0, tgt_corner: int = 0) -> float | None:
        t = self.truth(ref_corner, tgt_corner)
        if t is None:
            return None
        ref = self.board("reference")
        return float(np.linalg.norm(t - ref.spec.corner_xyz(ref_corner)))

    def to_json(self) -> dict:
        return {
            "format": FORMAT,
            "layout": self.layout,
            "monitor": self.monitor,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "pitch_mm": self.pitch_mm,
            "curve_mm": self.curve_mm,
            "boards": [
                {"name": b.spec.name, "square_px": b.square_px, "square_mm": b.spec.square_mm,
                 "origin_px": list(b.origin_px)}
                for b in self.boards
            ],
            "truth_mm": None if self.truth() is None else self.truth().tolist(),
            "known_mm": self.known_mm(),
            "targets": {k: list(v) for k, v in self.targets.items()},
            "target_points_mm": {k: v.tolist() for k, v in self.target_points().items()},
        }

    @classmethod
    def from_json(cls, data: dict) -> "Scene":
        if data.get("format") != FORMAT:
            raise ValueError(f"unsupported scene format: {data.get('format')}")
        pitch = data["pitch_mm"]
        curve = float(data.get("curve_mm") or 0.0)
        boards = [
            PlacedBoard(replace(BOARDS[b["name"]].scaled(b["square_px"] * pitch), bend_mm=curve), b["square_px"],
                        tuple(b["origin_px"]))
            for b in data["boards"]
        ]
        targets = {k: tuple(v) for k, v in data.get("targets", {}).items()}
        return cls(data["width_px"], data["height_px"], pitch, data["layout"], boards, data.get("monitor", ""), targets,
                   curve)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=2))

    @classmethod
    def load(cls, path: str | Path) -> "Scene":
        return cls.from_json(json.loads(Path(path).read_text()))


# -- curved monitors ----------------------------------------------------------------------------
# A curved monitor bends left-right around a vertical axis (an "1800R" screen: radius
# 1800 mm). A board drawn on it is bent with it, not flat, but every measurement
# treats a board as flat: a board is only usable while its bend is far below the
# accuracy wanted. The bend (sagitta) of a board w mm wide on radius R: R (1 - cos(w / 2R)).
FLAT_ENOUGH_MM = 0.05  # bend that costs nothing measurable
TOO_BENT_MM = 0.2  # worse than the measurements themselves


def curve_sag_mm(width_mm: float, radius_mm: float) -> float:
    """How far a board `width_mm` wide (along the screen) bends out of its flat plane
    on a screen curved with `radius_mm` (0: flat)."""
    if not radius_mm or radius_mm <= 0:
        return 0.0
    return float(radius_mm * (1.0 - np.cos(min(width_mm / (2.0 * radius_mm), np.pi / 2))))


def flat_width_mm(radius_mm: float, sag_mm: float = FLAT_ENOUGH_MM) -> float:
    """The widest board that stays within `sag_mm` of flat on that curve."""
    if not radius_mm or radius_mm <= 0:
        return float("inf")
    return float(2.0 * radius_mm * np.arccos(1.0 - sag_mm / radius_mm))


def scene_bend(scene: "Scene", radius_mm: float) -> list[dict]:
    """Each board of a scene on a curved screen: its width and bend (mm), and a verdict
    (ok / warn / bad)."""
    out = []
    for b in scene.boards:
        w = b.spec.size_mm[0]
        sag = curve_sag_mm(w, radius_mm)
        out.append({"board": b.spec.name, "width_mm": round(w, 1), "sag_mm": round(sag, 3),
                    "level": "ok" if sag <= FLAT_ENOUGH_MM else "warn" if sag <= TOO_BENT_MM else "bad"})
    return out


def make_scene(width_px: int, height_px: int, pitch_mm: float, layout: str, monitor: str = "",
               curve_mm: float = 0.0) -> Scene:
    """A layout on a screen; ``curve_mm``: a curved screen's radius (0: flat)."""
    if layout not in LAYOUTS:
        raise ValueError(f"layout must be one of {LAYOUTS}")
    m = max(16, round(0.04 * height_px))  # white margin (quiet zone) around boards
    curve_mm = float(curve_mm or 0.0)

    def placed(spec: BoardSpec, sq: int, x: int, y: int) -> PlacedBoard:
        return PlacedBoard(replace(spec.scaled(sq * pitch_mm), bend_mm=curve_mm), sq, (x, y))

    def centred(spec: BoardSpec) -> list[PlacedBoard]:
        sq = min((width_px - 2 * m) // spec.squares_x, (height_px - 2 * m) // spec.squares_y)
        x = (width_px - sq * spec.squares_x) // 2
        y = (height_px - sq * spec.squares_y) // 2
        return [placed(spec, sq, x, y)]

    targets: dict[str, tuple[int, int]] = {}
    if layout == "touch":
        # Reference board in the left ~45 % of the screen; touch targets to its right
        # and above / below it, spread out to test different distances.
        rsq = int(min((0.45 * width_px - 2 * m) / REFERENCE.squares_x, (0.6 * height_px) / REFERENCE.squares_y))
        bw, bh = rsq * REFERENCE.squares_x, rsq * REFERENCE.squares_y
        rx, ry = m, (height_px - bh) // 2
        boards = [placed(REFERENCE, rsq, rx, ry)]
        cx = rx + bw // 2
        above, below = ry // 2, ry + bh + (height_px - ry - bh) // 2
        right = [round(width_px * f) for f in (0.6, 0.75, 0.9)]
        rows = [round(height_px * 0.25), round(height_px * 0.75)]
        names = iter(f"T{i}" for i in range(1, 20))
        for y in rows:
            for x in right:
                targets[next(names)] = (x, y)
        targets[next(names)] = (cx, above)
        targets[next(names)] = (cx, below)
    elif layout == "calib":
        boards = centred(REFERENCE)
    elif layout in ("reference", "target"):
        boards = centred(BOARDS[layout])
    else:
        # Reference at the left edge, target at the right edge, keeping the printed
        # size ratio between them (target square = 25/30 of the reference square).
        ratio = TARGET.square_mm / REFERENCE.square_mm
        by_width = (width_px - 3 * m) / (REFERENCE.squares_x + TARGET.squares_x * ratio)
        by_height = (height_px - 2 * m) / REFERENCE.squares_y
        rsq = int(min(by_width, by_height))
        tsq = round(rsq * ratio)
        ry = (height_px - rsq * REFERENCE.squares_y) // 2
        ty = (height_px - tsq * TARGET.squares_y) // 2
        boards = [
            placed(REFERENCE, rsq, m, ry),
            placed(TARGET, tsq, width_px - m - tsq * TARGET.squares_x, ty),
        ]
    return Scene(width_px, height_px, pitch_mm, layout, boards, monitor, targets, curve_mm)


def show(scene: Scene, monitor: Monitor, seconds: float | None = None) -> tuple[int, int]:
    """Full-screen the scene on the monitor until Esc/q (or `seconds`).

    Returns the window's drawable size, which must equal the scene size for the
    boards to be shown 1:1.
    """
    set_dpi_aware()
    name = "Spatial Point Tracker - Esc to close"
    img = scene.image()
    cv2.namedWindow(name, cv2.WINDOW_NORMAL)
    cv2.moveWindow(name, monitor.x + 50, monitor.y + 50)
    cv2.setWindowProperty(name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
    cv2.imshow(name, img)
    cv2.setWindowProperty(name, cv2.WND_PROP_TOPMOST, 1)  # in front of other applications
    for _ in range(5):
        cv2.waitKey(30)
    _, _, w, h = cv2.getWindowImageRect(name)
    limit = None if seconds is None else int(seconds * 1000)
    waited = 0
    while True:
        key = cv2.waitKey(100)
        waited += 100
        if key in (27, ord("q")):
            break
        if cv2.getWindowProperty(name, cv2.WND_PROP_VISIBLE) < 1:
            break
        if limit is not None and waited >= limit:
            break
    cv2.destroyWindow(name)
    return w, h
