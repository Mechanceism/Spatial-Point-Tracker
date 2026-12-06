"""The board screen: boards shown full screen on a monitor (the Kamvas), kept open.

Like ``python -m spt show``, but the window lives on its own thread for as long as
the UI runs, and the page switches the layout (calibrate, measure, touch, ...)
without closing it. Every layout shown is saved as its scene file
(output/scenes/scene_<layout>.json), the exact truth the measuring jobs use.
"""

from __future__ import annotations

import queue
import threading
from pathlib import Path

import cv2

from .. import paths
from ..display import LAYOUTS, Scene, list_monitors, make_scene, set_dpi_aware

WINDOW = "SPT board screen"


def last_pitch(monitor_name: str) -> float | None:
    """The pixel pitch last used on this monitor (from the saved scene files)."""
    best = None
    for p in Path(paths.SCENES).glob("scene_*.json"):
        try:
            s = Scene.load(p)
        except Exception:  # noqa: BLE001
            continue
        if s.monitor == monitor_name:
            if best is None or p.stat().st_mtime > best[0]:
                best = (p.stat().st_mtime, s.pitch_mm)
    return None if best is None else best[1]


class BoardScreen:
    def __init__(self, save_scenes: bool = True):
        self.save_scenes = save_scenes
        self._commands: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self.shown: dict | None = None  # monitor, layout, pitch_mm, size_ok, scene file
        self.error = ""

    def monitors(self) -> list[dict]:
        try:
            mons = list_monitors()
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return []
        return [{"index": m.index, "name": m.name, "width": m.width, "height": m.height, "primary": m.primary,
                 "pitch_mm": last_pitch(m.name)} for m in mons]

    def show(self, monitor: int, layout: str, pitch_mm: float) -> dict:
        if layout not in LAYOUTS:
            raise ValueError(f"layout must be one of {LAYOUTS}")
        if not pitch_mm or pitch_mm <= 0:
            raise ValueError("give the screen's pixel pitch (mm)")
        mon = {m.index: m for m in list_monitors()}.get(monitor)
        if mon is None:
            raise ValueError(f"no monitor {monitor}")
        scene = make_scene(mon.width, mon.height, pitch_mm, layout, monitor=mon.name)
        out = paths.scene(layout)
        if self.save_scenes:
            out.parent.mkdir(parents=True, exist_ok=True)
            scene.save(out)
        self._ensure_thread()
        self._commands.put(("show", scene, mon))
        self.shown = {"monitor": monitor, "layout": layout, "pitch_mm": pitch_mm, "size_ok": None,
                      "scene": str(out) if self.save_scenes else None}
        return self.shown

    def show_image(self, image, layout: str = "screen calibration") -> None:
        """Show a picture of the job's own (full screen, 1:1) on the monitor showing now;
        ``shown`` keeps its monitor and pitch, with no scene file."""
        if self.shown is None:
            raise ValueError("show the board screen first (its monitor and pitch)")
        mon = {m.index: m for m in list_monitors()}.get(self.shown["monitor"])
        if mon is None:
            raise ValueError(f"no monitor {self.shown['monitor']}")
        self._ensure_thread()
        self._commands.put(("image", image, mon))
        self.shown = dict(self.shown, layout=layout, scene=None)

    def hide(self) -> None:
        if self._thread is not None:
            self._commands.put(("hide",))
        self.shown = None

    def stop(self) -> None:
        if self._thread is not None:
            self._commands.put(("stop",))
            self._thread.join(timeout=3.0)
            self._thread = None
        self.shown = None

    def state(self) -> dict | None:
        return None if self.shown is None else dict(self.shown, error=self.error)

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="ui-board-screen", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        # The window belongs to this thread: create, update and pump it only here.
        set_dpi_aware()
        open_ = False
        while True:
            try:
                cmd = self._commands.get(timeout=0.05)
            except queue.Empty:
                cmd = None
            if cmd is not None:
                if cmd[0] == "stop":
                    break
                if cmd[0] == "hide":
                    if open_:
                        cv2.destroyWindow(WINDOW)
                        open_ = False
                elif cmd[0] in ("show", "image"):
                    mon = cmd[2]
                    picture = cmd[1].image() if cmd[0] == "show" else cmd[1]
                    if not open_:
                        cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
                        open_ = True
                    cv2.moveWindow(WINDOW, mon.x + 50, mon.y + 50)
                    cv2.setWindowProperty(WINDOW, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
                    cv2.imshow(WINDOW, picture)
                    for _ in range(5):
                        cv2.waitKey(30)
                    _, _, w, h = cv2.getWindowImageRect(WINDOW)
                    ok = (w, h) == (mon.width, mon.height)
                    if self.shown is not None:
                        self.shown["size_ok"] = ok
                    self.error = "" if ok else (f"the window is {w} x {h}, not {mon.width} x {mon.height}: "
                                                "the boards are scaled and the scene file is wrong")
            if open_:
                cv2.waitKey(1)
                if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:  # closed by hand
                    open_ = False
                    self.shown = None
        if open_:
            cv2.destroyWindow(WINDOW)
