"""The live pivot session (shared by `pivot` and the UI), driven with rendered
pictures of a probe tilting about its tip."""

import json

import numpy as np
import pytest
from synth import K, SIZE, render, rot

from spt import paths
from spt.calibration import CameraCalibration
from spt.pivot_session import PivotCam, PivotConfig, PivotSession
from spt.pose import Pose
from spt.probe import load_probe, screen_probe

TIP = np.array([29.9, -60.2, 15.0])  # probe frame
PIVOT = np.array([0.0, -80.0, 380.0])  # camera frame: board centred in view


def frames(steps: int, step_deg: float = 2.0, pivot=PIVOT):
    """Probe pictures tilting about the tip in a widening spiral (5 -> 25 deg), about
    `step_deg` apart."""
    probe = screen_probe("s23", 1080, 2340, 25.4 / 425)
    out = []
    a = 0.0
    for i in range(steps):
        radius = 5 + 20 * i / max(1, steps - 1)
        a += step_deg / radius  # radians: ~step_deg of tilt per frame along the spiral
        R = rot(radius * np.cos(a), radius * np.sin(a), 0)
        pose = Pose(R, pivot - R @ TIP)
        out.append(render([(probe.board, pose.R, pose.t)], px_per_mm=12))
    return probe, out


@pytest.fixture(scope="module")
def rendered():
    return frames(36)


def test_session_samples_solves_and_says_done(rendered, tmp_path, monkeypatch):
    probe, images = rendered
    calib = CameraCalibration(SIZE, K.copy(), np.zeros(5))
    beeps = []
    cfg = PivotConfig(samples=20, spread=15.0, lift_after=10)
    s = PivotSession(probe, [PivotCam(0, "cam", calib)], cfg, beep=lambda f, ms: beeps.append(f))
    assert s.hint() == "show the probe to the camera"
    states = [s.add(0, n, img) for n, img in enumerate(images, 1)]
    assert states.count("sample") >= 30
    assert s.done and 1800 in beeps
    assert s.hint().startswith("DONE")
    # One camera, 36 frames: ~1 mm along the probe axis is the known single-camera bias.
    assert np.linalg.norm(s.result.tip - TIP) < 1.5, s.result.tip
    nums = s.numbers()
    assert nums["samples"].endswith("/ 20") and "mm" in nums["residual"] and nums["cam"].startswith("sample")

    # Drawing on the full picture and on a half-size view (the UI's) marks the tip.
    full = np.dstack([images[-1]] * 3)
    s.draw(0, full)
    half = np.ascontiguousarray(full[::2, ::2]) * 0 + 128
    s.draw(0, half, scale=0.5)
    assert (half[..., 2] > 200).any()  # red tip circle / border drawn

    # The ball leaves the hole: tip 6 mm away from the pivot -> lifted, not sampled.
    n = len(s.poses)
    _, moved = frames(2, pivot=PIVOT + [0, 0, 6.0])
    assert s.add(0, 100, moved[0]) in ("lifted", "fast")
    assert s.add(0, 101, moved[1]) == "lifted"
    assert len(s.poses) == n and 500 in beeps and s.hint().startswith("BALL LIFTED")

    # Save: tip into the probe file, raw samples next to the other pivots.
    monkeypatch.setattr(paths, "MEASUREMENTS", tmp_path / "measurements")
    pfile = tmp_path / "s23.probe.json"
    probe.save(pfile)
    lines = s.save(pfile, ["cam.calib.json"], tip="ball", ball_radius_mm=5.0)
    saved = load_probe(pfile)
    assert np.linalg.norm(np.array(saved.tip.offset) - TIP) < 1.5
    assert saved.tip.kind == "ball" and saved.tip.radius_mm == 5.0
    assert any(line.startswith("Pivot calibration:") for line in lines)
    raw = list((tmp_path / "measurements" / "pivot").glob("*.json"))
    assert len(raw) == 1 and len(json.loads(raw[0].read_text())["samples"]) == n


def test_session_needs_samples_to_save(tmp_path):
    probe = screen_probe("s23", 1080, 2340, 25.4 / 425)
    s = PivotSession(probe, [PivotCam(0, "cam", CameraCalibration(SIZE, K.copy(), np.zeros(5)))])
    with pytest.raises(ValueError, match="not enough"):
        s.save(tmp_path / "p.probe.json", [])
    with pytest.raises(ValueError):
        PivotSession(probe, [])
