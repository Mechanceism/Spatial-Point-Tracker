"""Camera calibration from a screen: the camera stays still, the screen moves.

Moving a camera (or a printed board) by hand shakes, and a held board is never quite
still. Here the camera sits on a stand and a flat screen (the board screen) is put
down in front of it at several **placements**: different parts of the view, nearer
and farther, tilted different ways. At each placement, once the screen holds still,
the screen **steps a board across itself** (show, settle, grab a frame, next): every
corner's place on the screen is known exactly (pixel pitch), and nothing moves while
a frame is taken. All the frames of one placement lie on one plane at one pose, so
they make one calibration view with many points.

Why placements and not only animation: what the screen draws stays on its glass, one
plane. Calibration needs that plane seen at several real tilts and places (one plane
alone can't give the focal length); a drawn tilt or a drawn zoom adds nothing. The
animation fills each placement's part of the view densely and without blur. A small
screen covers one section of the view per placement: the coverage grid shows which
sections still need one.

The logic here is independent of cameras and windows (tests feed it detections);
the UI's Calibrate on screen job drives the screen and the camera.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .boards import REFERENCE, BoardSpec
from .calibration import CameraCalibration, coverage_fraction
from .detect import BoardDetector, Detection
from .display import PlacedBoard, Scene, make_scene

STATIC = -1  # what the screen shows between sweeps: the whole board, to place the screen


@dataclass
class ScreenCalConfig:
    grid: tuple[int, int] = (8, 6)  # coverage cells over the camera picture
    min_corners: int = 12
    still_px: float = 0.6  # the screen counts as still: corners moving less per frame (median)
    still_frames: int = 10
    settle_s: float = 0.3  # after a new board is shown, before a frame is used (refresh + camera delay)
    step_timeout_s: float = 1.2  # a step not seen in time is skipped (seen out of place: the screen moved)
    min_steps: float = 0.5  # a placement needs this share of its steps seen
    match_px: float = 10.0  # a step's corners must fall where the placement says (else: stale frame or moved)
    sizes: tuple[float, ...] = (0.62, 0.4)  # board heights in the sweep, as a fraction of the screen's
    positions: tuple[int, int] = (3, 3)  # sweep positions across the screen per size (columns, rows)
    novel_tilt_deg: float = 10.0
    min_placements: int = 6
    target_coverage: float = 0.7
    min_tilt_deg: float = 20.0
    max_rms: float = 0.6
    reject_factor: float = 3.0
    rational: bool = False


@dataclass
class Placement:
    obj: np.ndarray  # (n, 3) screen points (mm, z = 0), every step's corners
    img: np.ndarray  # (n, 2) pixels
    tilt: tuple[float, float]
    region: tuple[int, int]
    cells: set[tuple[int, int]] = field(default_factory=set)


@dataclass
class ScreenStep:
    state: str  # none, few, moving, holding, same, sweeping, placed, dropped, rejected
    message: str = ""
    still: float = 0.0  # hold-still progress 0..1


def sweep_boards(width_px: int, height_px: int, pitch_mm: float, cfg: ScreenCalConfig) -> list[PlacedBoard]:
    """The boards the screen steps through at a placement: each size at a grid of
    positions from corner to corner of the screen."""
    out = []
    m = max(8, round(0.02 * height_px))
    for frac in cfg.sizes:
        sq = max(8, int(frac * height_px / REFERENCE.squares_y))
        bw, bh = sq * REFERENCE.squares_x, sq * REFERENCE.squares_y
        nx, ny = cfg.positions
        xs = np.linspace(m, max(m, width_px - m - bw), nx) if nx > 1 else [(width_px - bw) / 2]
        ys = np.linspace(m, max(m, height_px - m - bh), ny) if ny > 1 else [(height_px - bh) / 2]
        for j, y in enumerate(ys):
            row = list(xs) if j % 2 == 0 else list(xs)[::-1]  # snake: small jumps between steps
            for x in row:
                out.append(PlacedBoard(REFERENCE.scaled(sq * pitch_mm), sq, (int(round(x)), int(round(y)))))
    return out


def screen_points(placed: PlacedBoard, pitch_mm: float, obj: np.ndarray) -> np.ndarray:
    """A shown board's corner points (its own frame, mm) on the screen (mm, z = 0):
    the screen's x / y run the same way as the board's."""
    off = np.array([placed.origin_px[0] * pitch_mm, placed.origin_px[1] * pitch_mm, 0.0])
    return np.asarray(obj, np.float64).reshape(-1, 3) + off


class ScreenCalibrator:
    def __init__(self, width_px: int, height_px: int, pitch_mm: float, image_size: tuple[int, int],
                 config: ScreenCalConfig | None = None):
        self.cfg = config or ScreenCalConfig()
        self.pitch = pitch_mm
        self.screen_size = (width_px, height_px)
        self.image_size = image_size
        self.static_scene = make_scene(width_px, height_px, pitch_mm, "calib")
        self.static_board = self.static_scene.board("reference")
        self.steps = sweep_boards(width_px, height_px, pitch_mm, self.cfg)
        self._detectors: dict[float, BoardDetector] = {}
        self.placements: list[Placement] = []
        self.calibration: CameraCalibration | None = None
        self.want = STATIC  # what the screen should show (STATIC or a step index)
        self.shown_at: float | None = None  # when it showed it (set by the driver: shown())
        self._prev: Detection | None = None
        self._still = 0
        self._H: np.ndarray | None = None  # screen mm -> picture, at this placement
        self._static_view: tuple | None = None
        self._step_obj: list[np.ndarray] = []
        self._step_img: list[np.ndarray] = []
        w, h = image_size
        self._guess = np.array([[0.8 * w, 0, w / 2], [0, 0.8 * w, h / 2], [0, 0, 1.0]])
        self.last_det: Detection | None = None
        self.miss = ""  # why the current step isn't taken yet
        self.skipped: list[int] = []  # steps of this placement not seen

    # -- what to show ------------------------------------------------------------------
    def image(self, which: int) -> np.ndarray:
        if which == STATIC:
            return self.static_scene.image()
        w, h = self.screen_size
        return Scene(w, h, self.pitch, "screen-calibration", [self.steps[which]]).image()

    def shown(self, t: float) -> None:
        """The driver showed ``want`` at time ``t``."""
        self.shown_at = t

    def _detector(self, spec: BoardSpec) -> BoardDetector:
        if spec.square_mm not in self._detectors:
            self._detectors[spec.square_mm] = BoardDetector(spec)
        return self._detectors[spec.square_mm]

    # -- per frame ---------------------------------------------------------------------
    def update(self, gray, t: float) -> ScreenStep:
        if self.want == STATIC:
            return self._placing(gray, t)
        return self._sweeping(gray, t)

    def _placing(self, gray, t: float) -> ScreenStep:
        cfg = self.cfg
        if self.shown_at is None or t < self.shown_at + cfg.settle_s:
            return ScreenStep("moving", "showing the board")
        det = self._detector(self.static_board.spec).detect(gray)
        self.last_det = det
        if det is None or len(det) < cfg.min_corners:
            self._prev, self._still = None, 0
            return ScreenStep("none" if det is None else "few",
                              "put the screen in view of the camera" if det is None else "more of the screen in view")
        motion = self._motion(det)
        self._prev = det
        if motion is None or motion > cfg.still_px:
            self._still = 0
            return ScreenStep("moving", "hold the screen still")
        self._still += 1
        if self._still < cfg.still_frames:
            return ScreenStep("holding", "hold still...", self._still / cfg.still_frames)
        obj, img = self._detector(self.static_board.spec).match(det)
        obj = screen_points(self.static_board, self.pitch, obj)
        view = self._view(obj, img)
        if not self._is_new(view):  # (also: just swept here)
            return ScreenStep("same", "already have this placement: move the screen to the red cells, or tilt it", 1.0)
        H, _ = cv2.findHomography(obj[:, :2], img)
        if H is None:
            return ScreenStep("few", "more of the screen in view")
        self._H, self._static_view = H, view
        self._step_obj, self._step_img, self.skipped = [], [], []
        self.want, self.shown_at = 0, None
        return ScreenStep("sweeping", "keep the screen still: the board steps across it")

    def _sweeping(self, gray, t: float) -> ScreenStep:
        cfg = self.cfg
        k = self.want
        if self.shown_at is None or t < self.shown_at + cfg.settle_s:
            return ScreenStep("sweeping", f"step {k + 1} / {len(self.steps)}", k / len(self.steps))
        placed = self.steps[k]
        det = self._detector(placed.spec).detect(gray)
        self.last_det = det
        ok = det is not None and len(det) >= cfg.min_corners
        moved = False
        if not ok:
            self.miss = f"board seen with {0 if det is None else len(det)} corners (need {cfg.min_corners})"
        else:
            obj, img = self._detector(placed.spec).match(det)
            obj = screen_points(placed, self.pitch, obj)
            pred = cv2.perspectiveTransform(obj[:, :2].reshape(-1, 1, 2), self._H).reshape(-1, 2)
            off = float(np.median(np.linalg.norm(pred - img, axis=1)))
            ok = off <= cfg.match_px
            moved = not ok
            self.miss = f"board {off:.0f} px from where the screen was"
        if not ok:
            if t <= self.shown_at + cfg.step_timeout_s:
                return ScreenStep("sweeping", f"step {k + 1} / {len(self.steps)}", k / len(self.steps))
            if moved:
                return self._drop(f"step {k + 1}: {self.miss}: the screen moved. That placement is dropped: "
                                  "hold the screen still and it starts again")
            self.skipped.append(k)  # not seen (too steep, glare, out of view): the rest still count
        else:
            self._step_obj.append(obj)
            self._step_img.append(img)
        if k + 1 < len(self.steps):
            self.want, self.shown_at = k + 1, None
            return ScreenStep("sweeping", f"step {k + 2} / {len(self.steps)}", (k + 1) / len(self.steps))
        return self._finish_placement()

    def _drop(self, why: str) -> ScreenStep:
        self.want, self.shown_at = STATIC, None
        self._prev, self._still = None, 0
        return ScreenStep("dropped", why)

    def _finish_placement(self) -> ScreenStep:
        if len(self._step_obj) < max(2, self.cfg.min_steps * len(self.steps)):
            return self._drop(f"the board was seen in only {len(self._step_obj)} of {len(self.steps)} steps: face "
                              "the screen more toward the camera (or out of glare), nearer, and hold still")
        obj, img = np.vstack(self._step_obj), np.vstack(self._step_img)
        sv = self._static_view
        self.placements.append(Placement(obj, img, sv.tilt, sv.region, self._cells(img)))
        self.want, self.shown_at = STATIC, None
        self._prev, self._still = None, 0
        try:
            if len(self.placements) >= 3 and self._recalibrate():
                return ScreenStep("rejected", "that placement didn't fit the others (moved during the sweep?): dropped")
        except cv2.error:  # not solvable yet (placements too alike): more will come
            pass
        return ScreenStep("placed", f"placement {len(self.placements)} done: move or tilt the screen to the next")

    def _motion(self, det: Detection) -> float | None:
        if self._prev is None:
            return None
        common, a, b = np.intersect1d(self._prev.ids, det.ids, return_indices=True)
        if len(common) < 4:
            return None
        return float(np.median(np.linalg.norm(self._prev.corners[a] - det.corners[b], axis=1)))

    # -- placements --------------------------------------------------------------------
    def _cells(self, pts: np.ndarray) -> set[tuple[int, int]]:
        gx, gy = self.cfg.grid
        w, h = self.image_size
        xs = np.clip((pts[:, 0] / w * gx).astype(int), 0, gx - 1)
        ys = np.clip((pts[:, 1] / h * gy).astype(int), 0, gy - 1)
        return set(zip(xs.tolist(), ys.tolist()))

    def _view(self, obj: np.ndarray, img: np.ndarray) -> Placement:
        K = self.calibration.camera_matrix if self.calibration else self._guess
        dist = self.calibration.dist_coeffs if self.calibration else np.zeros(5)
        _, rvec, _ = cv2.solvePnP(obj, img.astype(np.float64), K, dist, flags=cv2.SOLVEPNP_IPPE)
        n = cv2.Rodrigues(rvec)[0][:, 2]
        tilt = (float(np.degrees(np.arctan2(n[0], n[2]))), float(np.degrees(np.arctan2(n[1], n[2]))))
        w, h = self.image_size
        cx, cy = img.mean(axis=0)
        return Placement(obj, img, tilt, (min(2, int(cx / w * 3)), min(2, int(cy / h * 3))), self._cells(img))

    def _is_new(self, view: Placement) -> bool:
        if view.cells - self.covered_cells:
            return True
        return not any(p.region == view.region and max(abs(p.tilt[0] - view.tilt[0]), abs(p.tilt[1] - view.tilt[1]))
                       < self.cfg.novel_tilt_deg for p in self.placements)

    def _run(self) -> CameraCalibration:
        flags = cv2.CALIB_RATIONAL_MODEL if self.cfg.rational else 0
        obj = [p.obj.astype(np.float32) for p in self.placements]
        img = [p.img.astype(np.float32) for p in self.placements]
        rms, K, dist, _r, _t, std_int, _s, per_view = cv2.calibrateCameraExtended(
            obj, img, self.image_size, None, None, flags=flags)
        std = np.asarray(std_int).ravel()
        return CameraCalibration(
            image_size=tuple(self.image_size), camera_matrix=np.asarray(K, np.float64),
            dist_coeffs=np.asarray(dist, np.float64).ravel(), rms_px=float(rms),
            std_intrinsics={k: float(v) for k, v in zip(("fx", "fy", "cx", "cy"), std[:4])},
            views=[{"file": f"placement{i + 1:02d}", "corners": int(len(p.obj)), "error_px": float(e)}
                   for i, (p, e) in enumerate(zip(self.placements, np.ravel(per_view)))],
            board={"name": "reference (on screen)", "pitch_mm": self.pitch, "screen_px": list(self.screen_size)},
            coverage=coverage_fraction(img, self.image_size))

    def _recalibrate(self) -> bool:
        """Calibrate on every placement; drop the newest if it fits much worse."""
        calib = self._run()
        errors = [v["error_px"] for v in calib.views]
        if len(errors) > 3 and errors[-1] > max(1.0, self.cfg.reject_factor * float(np.median(errors))):
            self.placements.pop()
            self.calibration = self._run()
            return True
        self.calibration = calib
        return False

    # -- progress ----------------------------------------------------------------------
    @property
    def covered_cells(self) -> set[tuple[int, int]]:
        out: set[tuple[int, int]] = set()
        for p in self.placements:
            out |= p.cells
        return out

    @property
    def coverage(self) -> float:
        gx, gy = self.cfg.grid
        return len(self.covered_cells) / (gx * gy)

    @property
    def tilt_range(self) -> tuple[float, float]:
        if not self.placements:
            return 0.0, 0.0
        return (max(abs(p.tilt[0]) for p in self.placements), max(abs(p.tilt[1]) for p in self.placements))

    @property
    def rms(self) -> float | None:
        return self.calibration.rms_px if self.calibration else None

    def done(self) -> bool:
        cfg = self.cfg
        tx, ty = self.tilt_range
        return (len(self.placements) >= cfg.min_placements and self.coverage >= cfg.target_coverage
                and tx >= cfg.min_tilt_deg and ty >= cfg.min_tilt_deg
                and self.rms is not None and self.rms <= cfg.max_rms)

    def hint(self) -> str:
        """What the next placement should be."""
        cfg = self.cfg
        if self.coverage < cfg.target_coverage:
            return f"place the screen {self.where_next()} (a red part of the view), tilted, and hold still"
        tx, ty = self.tilt_range
        if tx < cfg.min_tilt_deg:
            return "turn the screen more to the left or right (about 30 deg) and hold still"
        if ty < cfg.min_tilt_deg:
            return "tilt the screen more forward or back (about 30 deg) and hold still"
        if self.rms is not None and self.rms > cfg.max_rms:
            return "the error is high: check the camera's focus and that the screen is clean and not glaring"
        if len(self.placements) < cfg.min_placements:
            return "keep going: new places and tilts, nearer and farther"
        return "DONE: Save writes the calibration (or keep adding placements)"

    def where_next(self) -> str:
        """The part of the view with the most red cells, in words."""
        gx, gy = self.cfg.grid
        covered = self.covered_cells
        best, name = -1, "in the middle of the view"
        names = {(0, 0): "at the top left", (1, 0): "at the top", (2, 0): "at the top right",
                 (0, 1): "at the left", (1, 1): "in the middle", (2, 1): "at the right",
                 (0, 2): "at the bottom left", (1, 2): "at the bottom", (2, 2): "at the bottom right"}
        for (rx, ry), text in names.items():
            cells = [(x, y) for x in range(gx) for y in range(gy)
                     if min(2, x * 3 // gx) == rx and min(2, y * 3 // gy) == ry]
            red = sum(c not in covered for c in cells)
            if red > best:
                best, name = red, text + " of the view"
        return name


def save_screen_calibration(cal: ScreenCalibrator, out, obs_dir, camera: dict) -> list[str]:
    """Save the calibration (an older file at ``out`` moves to old/) and every
    placement's points (screen mm and pixels: it can be redone offline). Returns the
    report lines."""
    import json
    import shutil
    import time
    from pathlib import Path

    from .guided import rms_verdict

    calib = cal.calibration
    if calib is None:
        raise ValueError(f"only {len(cal.placements)} placements; need at least 3. Nothing saved.")
    out, obs_dir = Path(out), Path(obs_dir)
    obs_dir.mkdir(parents=True, exist_ok=True)
    (obs_dir / "placements.json").write_text(json.dumps(
        {"camera": camera.get("name"), "size": list(cal.image_size), "screen_px": list(cal.screen_size),
         "pitch_mm": cal.pitch, "placements": [{"obj_mm": np.round(p.obj, 4).tolist(),
                                                "px": np.round(p.img, 3).tolist(), "tilt_deg": list(p.tilt)}
                                               for p in cal.placements]}))
    calib.camera = dict(camera)
    K, std = calib.camera_matrix, calib.std_intrinsics
    tx, ty = cal.tilt_range
    lines = [f"Calibration on the screen ({cal.screen_size[0]} x {cal.screen_size[1]} px, pitch {cal.pitch:g} mm)",
             f"  image size      {cal.image_size[0]} x {cal.image_size[1]}",
             f"  placements      {len(cal.placements)} ({sum(len(p.obj) for p in cal.placements)} corners), "
             f"tilt L/R {tx:.0f}, F/B {ty:.0f} deg",
             f"  RMS error       {calib.rms_px:.3f} px   {rms_verdict(calib.rms_px)}",
             f"  fx, fy          {K[0, 0]:.1f} +/- {std.get('fx', 0):.1f},  {K[1, 1]:.1f} +/- {std.get('fy', 0):.1f} px",
             f"  cx, cy          {K[0, 2]:.1f} +/- {std.get('cx', 0):.1f},  {K[1, 2]:.1f} +/- {std.get('cy', 0):.1f} px",
             f"  distortion      {np.array2string(calib.dist_coeffs, precision=4, suppress_small=True)}",
             f"  frame coverage  {calib.coverage:.0%}",
             f"  done criteria   {'met' if cal.done() else 'NOT met (saved anyway)'}"]
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        old = out.parent / "old" / f"{out.name.removesuffix('.calib.json')}_{time.strftime('%Y%m%d_%H%M%S')}.calib.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(out), str(old))
        lines.append(f"  the previous calibration moved to {old}")
    calib.save(out)
    lines += [f"wrote {out}", f"saved the placements' points to {obs_dir / 'placements.json'}"]
    return lines
