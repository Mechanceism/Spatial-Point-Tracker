"""Calibrate on screen: a fixed camera, the screen placed around its view, a board
stepped across the screen at each placement."""

import cv2
import numpy as np
from synth import K, SIZE, rot

from spt.detect import Detection, Observed
from spt.screencal import STATIC, ScreenCalConfig, ScreenCalibrator

W, H, PITCH = 1920, 1080, 0.153  # the Kamvas: 294 x 165 mm


def placement(dx: float, dy: float, z: float, rx: float, ry: float):
    """Screen -> camera pose: the screen's centre at (dx, dy, z) mm, tilted rx / ry."""
    R = rot(rx, ry, 0)
    centre = np.array([W * PITCH / 2, H * PITCH / 2, 0.0])
    return R, np.array([dx, dy, z]) - R @ centre


def seen(cal: ScreenCalibrator, which: int, pose, rng, noise=0.1) -> Observed:
    """What the camera sees of the board the screen shows."""
    placed = cal.static_board if which == STATIC else cal.steps[which]
    spec = placed.spec
    n = (spec.squares_x - 1) * (spec.squares_y - 1)
    obj = np.array([spec.corner_xyz(i) for i in range(n)])
    obj = obj + [placed.origin_px[0] * PITCH, placed.origin_px[1] * PITCH, 0.0]
    R, t = pose
    px, _ = cv2.projectPoints(obj, cv2.Rodrigues(R)[0], t, K, None)
    px = px.reshape(-1, 2) + rng.normal(0, noise, (n, 2))
    inside = (px[:, 0] > 2) & (px[:, 0] < SIZE[0] - 2) & (px[:, 1] > 2) & (px[:, 1] < SIZE[1] - 2)
    det = Detection(px[inside].astype(np.float32), np.arange(n)[inside].astype(np.int32)) if inside.sum() else None
    return Observed({"reference": det} if det is not None else {}, SIZE)


class Driver:
    """The screen and the camera: shows what the calibrator wants, at 30 fps."""

    def __init__(self, cal):
        self.cal, self.t, self.on = cal, 0.0, None

    def frames(self, pose, n, rng, states=None):
        for _ in range(n):
            if self.cal.want != self.on:
                self.on = self.cal.want
                self.cal.shown(self.t)
            step = self.cal.update(seen(self.cal, self.on, pose, rng), self.t)
            if states is not None:
                states.append(step.state)
            self.t += 1 / 30
            if step.state in ("placed", "rejected", "dropped"):
                return step
        return None


PLACES = [(0, 0, 650, 0, 25), (-260, -170, 700, 20, -25), (260, -170, 700, -20, 25), (-260, 170, 700, -25, -20),
          (260, 170, 700, 25, 20), (0, -190, 600, 30, 0), (0, 190, 600, -30, 0), (-300, 0, 750, 0, -30),
          (300, 0, 750, 0, 30)]


def test_placements_swept_on_the_screen_calibrate_the_camera():
    rng = np.random.default_rng(1)
    cal = ScreenCalibrator(W, H, PITCH, SIZE, ScreenCalConfig(positions=(2, 2)))
    assert len(cal.steps) == 8
    d = Driver(cal)
    for i, p in enumerate(PLACES):
        states: list[str] = []
        step = d.frames(placement(*p), 400, rng, states)
        assert step is not None and step.state == "placed", (i, states[-5:])
        assert "holding" in states and "sweeping" in states
        d.frames(placement(p[0] + 40, p[1], p[2], p[3], p[4]), 3, rng)  # moved on
    assert len(cal.placements) == len(PLACES)
    assert len(cal.placements[0].obj) > 100  # every step's corners at the placement
    c = cal.calibration
    assert abs(c.camera_matrix[0, 0] - K[0, 0]) / K[0, 0] < 0.005 and abs(c.camera_matrix[0, 2] - K[0, 2]) < 4
    assert c.rms_px < 0.2 and cal.coverage >= 0.7 and cal.done()


def test_a_placement_held_again_is_not_new_and_a_screen_moved_mid_sweep_is_dropped():
    rng = np.random.default_rng(2)
    cal = ScreenCalibrator(W, H, PITCH, SIZE, ScreenCalConfig(positions=(2, 2)))
    d = Driver(cal)
    assert d.frames(placement(*PLACES[0]), 400, rng).state == "placed"
    states: list[str] = []
    assert d.frames(placement(*PLACES[0]), 60, rng, states) is None  # still there
    assert states[-1] == "same" and cal.want == STATIC
    d.frames(placement(*PLACES[1]), 1, rng)  # put down elsewhere
    states = []
    while cal.want == STATIC:
        d.frames(placement(*PLACES[1]), 1, rng, states)
    step = d.frames(placement(*PLACES[2]), 200, rng)  # moved while the board steps
    assert step.state == "dropped" and len(cal.placements) == 1
    assert "place the screen" in cal.hint()


def test_steps_the_camera_cant_see_are_skipped_the_placement_still_counts():
    rng = np.random.default_rng(4)
    cal = ScreenCalibrator(W, H, PITCH, SIZE, ScreenCalConfig(positions=(3, 2)))
    d = Driver(cal)
    step = d.frames(placement(-350, 0, 650, 0, 20), 800, rng)  # the screen's left edge off the picture
    assert step.state == "placed" and cal.skipped  # its left steps weren't seen
    assert len(cal.placements) == 1 and len(cal.skipped) < len(cal.steps) / 2
    cal2 = ScreenCalibrator(W, H, PITCH, SIZE, ScreenCalConfig(positions=(3, 2)))
    step = Driver(cal2).frames(placement(-380, 0, 650, 0, 20), 800, rng)  # most steps off: not enough
    assert step.state == "dropped" and "seen in only" in step.message and not cal2.placements
