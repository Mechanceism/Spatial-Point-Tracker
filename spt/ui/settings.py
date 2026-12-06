"""What the UI remembers between runs (output/ui/settings.json).

Recorded by the program as commands succeed, not by the page, so any page (another
browser, an app window, a future add-in) sees the same:

- ``cameras``: the cameras open last, as they were opened (calibration or camera
  name), in order; the page offers to reopen them (never automatically: the phone's
  camera only starts when asked);
- ``screen``: the board screen's monitor, layout and pitch;
- ``job``: the last job started; ``jobs``: each job's options as last started;
- ``project``: the project open last (opened again at start: it is only a file);
- ``overlay``: show the points / the wand's tip on the views (the page's eyes).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .. import paths

DEFAULTS = {"cameras": [], "screen": None, "job": "preview", "jobs": {}, "project": None,
            "overlay": {"points": True, "tip": True}}


class Settings:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else paths.UI_SETTINGS
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self) -> dict:
        data = json.loads(json.dumps(DEFAULTS))
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data.update({k: v for k, v in saved.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass  # none yet, or unreadable: start from the defaults
        return data

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)  # never a half-written file

    def get(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._data))

    # -- recorded by the server ----------------------------------------------------------------
    def camera_opened(self, spec: dict) -> None:
        spec = {k: v for k, v in spec.items() if v}
        with self._lock:
            cams = [c for c in self._data["cameras"] if c != spec]
            self._data["cameras"] = cams + [spec]
            self._save()

    def camera_closed(self, spec: dict) -> None:
        spec = {k: v for k, v in spec.items() if v}
        with self._lock:
            self._data["cameras"] = [c for c in self._data["cameras"] if c != spec]
            self._save()

    def screen_shown(self, monitor: int, layout: str, pitch_mm: float) -> None:
        with self._lock:
            self._data["screen"] = {"monitor": monitor, "layout": layout, "pitch_mm": pitch_mm}
            self._save()

    def monitor_curve(self, monitor_name: str) -> float:
        """A monitor's curve radius (mm; 0 = flat), as set in the Boards window."""
        with self._lock:
            return float((self._data.get("monitor_curve") or {}).get(monitor_name, 0.0))

    def set_monitor_curve(self, monitor_name: str, radius_mm: float) -> None:
        with self._lock:
            curves = dict(self._data.get("monitor_curve") or {})
            if radius_mm > 0:
                curves[monitor_name] = radius_mm
            else:
                curves.pop(monitor_name, None)
            self._data["monitor_curve"] = curves
            self._save()

    def project_opened(self, name: str | None) -> None:
        with self._lock:
            self._data["project"] = name
            self._save()

    def overlay_set(self, overlay: dict) -> None:
        with self._lock:
            self._data["overlay"] = dict(overlay)
            self._save()

    def job_started(self, name: str, options: dict) -> None:
        with self._lock:
            self._data["job"] = name
            self._data["jobs"][name] = dict(options)
            self._save()
