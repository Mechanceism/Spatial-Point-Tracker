"""Phone heat test: one row per second of what the phone reports while it detects.

The app sends a ``status`` message (thermal status, thermal headroom, battery
temperature, charging, camera state) and a frame per detection (with its detection
time). A heat test runs the phone like a live tool does (one lens, PC preview) for a
fixed time, logs both, and summarises the warm-up so two app versions or settings
can be compared on the same scene.

Thermal headroom is Android's forecast of how close the phone is to severe
throttling (1.0); the app's watchdog pauses the camera at 0.85.
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import numpy as np


@dataclass
class HeatRow:
    t_s: float  # seconds since the start
    status: str  # Android thermal status: none, light, moderate, ...
    headroom: float | None  # thermal headroom forecast (1.0 = severe throttling)
    battery_c: float | None
    charging: bool | None
    camera: str  # running, paused_warm, stopped
    fps: float  # detections received per second
    detect_ms: float | None  # mean detection time on the phone over that second
    markers: float | None  # mean markers per detection
    roi_share: float | None = None  # share of detections that searched only a tracking box (app 0.12+)
    exposure_ms: float | None = None  # sensor exposure (app 0.12+)
    camera_fps: float | None = None  # from the sensor frame duration (app 0.12+)
    level_pct: float | None = None  # battery charge (app 0.12+)
    current_ma: float | None = None  # battery current, + into the battery, - out of it (app 0.12+)
    voltage_mv: float | None = None


def _at(rows: list[HeatRow], t: float, key: str) -> float | None:
    """The value of `key` in the first row at or after `t` seconds that has one."""
    for r in rows:
        v = getattr(r, key)
        if r.t_s >= t and v is not None:
            return float(v)
    return None


def summarize(rows: list[HeatRow]) -> dict:
    """Warm-up figures: headroom and battery at the start, after 60 s and at the end,
    the rise per minute over the last half (where a level phone shows ~0), detection
    rate and time, and how long the camera was paused for heat."""
    if not rows:
        return {}
    end = rows[-1].t_s
    out: dict = {"seconds": round(end, 1)}
    for key in ("headroom", "battery_c"):
        out[f"{key}_start"] = _at(rows, 0.0, key)
        out[f"{key}_60s"] = _at(rows, 60.0, key)
        vals = [(r.t_s, getattr(r, key)) for r in rows if getattr(r, key) is not None]
        out[f"{key}_end"] = float(vals[-1][1]) if vals else None
        late = [(t, v) for t, v in vals if t >= end / 2]
        if len(late) >= 10 and late[-1][0] - late[0][0] > 0:
            t, v = np.array(late, float).T
            out[f"{key}_per_min_late"] = float(np.polyfit(t, v, 1)[0] * 60.0)
        else:
            out[f"{key}_per_min_late"] = None
    running = [r for r in rows if r.camera == "running"]
    out["fps"] = float(np.mean([r.fps for r in running])) if running else 0.0
    ms = [r.detect_ms for r in running if r.detect_ms is not None]
    out["detect_ms"] = float(np.mean(ms)) if ms else None
    mk = [r.markers for r in running if r.markers is not None]
    out["markers"] = float(np.mean(mk)) if mk else None
    vals = [r for r in running if r.current_ma is not None and r.voltage_mv is not None]
    # Power drawn from the battery (W): positive = the phone uses more than the cable gives.
    out["battery_w"] = float(np.mean([-r.current_ma * r.voltage_mv / 1e6 for r in vals])) if vals else None
    lv = [(r.t_s, r.level_pct) for r in rows if r.level_pct is not None]
    out["level_start"] = lv[0][1] if lv else None
    out["level_end"] = lv[-1][1] if lv else None
    for key in ("roi_share", "exposure_ms", "camera_fps", "current_ma"):
        v = [getattr(r, key) for r in running if getattr(r, key) is not None]
        out[key] = float(np.mean(v)) if v else None
    out["paused_s"] = float(sum(1 for r in rows if r.camera == "paused_warm"))
    out["worst_status"] = max((r.status for r in rows), key=_status_rank)
    out["charging"] = any(r.charging for r in rows)
    return out


_STATUS = ["none", "light", "moderate", "severe", "critical", "emergency", "shutdown"]


def _status_rank(s: str) -> int:
    return _STATUS.index(s) if s in _STATUS else -1


def save(rows: list[HeatRow], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=[x.name for x in fields(HeatRow)])
        wr.writeheader()
        for r in rows:
            wr.writerow(asdict(r))


def load(path: str | Path) -> list[HeatRow]:
    def num(v):
        return None if v in ("", "None") else float(v)

    rows = []
    with open(path, newline="") as f:
        for d in csv.DictReader(f):
            rows.append(HeatRow(float(d["t_s"]), d["status"], num(d["headroom"]), num(d["battery_c"]),
                                None if d["charging"] in ("", "None") else d["charging"] == "True",
                                d["camera"], float(d["fps"]), num(d["detect_ms"]), num(d["markers"]),
                                num(d.get("roi_share", "")), num(d.get("exposure_ms", "")), num(d.get("camera_fps", "")),
                                num(d.get("level_pct", "")), num(d.get("current_ma", "")), num(d.get("voltage_mv", ""))))
    return rows
