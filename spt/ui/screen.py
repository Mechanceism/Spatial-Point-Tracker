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


def window_name(monitor: int) -> str:
    return f"{WINDOW} {monitor}"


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
    """Board screens: one full-screen window per monitor (several at once, e.g. one per
    display). Two screens may show the same board (the same markers): fine while each
    camera sees only one of them; ``shared`` in a screen's state names the others, and
    the same layout on two monitors gets a scene file per monitor. ``state()`` is the
    main one, which the jobs use automatically: the one showing the reference board
    (the latest shown, if several), else the latest shown."""

    def __init__(self, save_scenes: bool = True):
        self.save_scenes = save_scenes
        self._commands: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.screens: dict[int, dict] = {}  # monitor -> layout, pitch_mm, size_ok, scene file, error, boards
        self._ids: dict[int, dict[str, set]] = {}  # monitor -> board name -> its marker IDs
        self._order = 0
        self.error = ""

    def monitors(self) -> list[dict]:
        try:
            mons = list_monitors()
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return []
        return [{"index": m.index, "name": m.name, "width": m.width, "height": m.height, "primary": m.primary,
                 "pitch_mm": last_pitch(m.name)} for m in mons]

    curve_of = staticmethod(lambda monitor_name: 0.0)  # a monitor's curve radius (mm); the UI server sets it

    def show(self, monitor: int, layout: str, pitch_mm: float) -> dict:
        """Show a layout on a monitor (its own window; another layout there replaces it).
        A curved monitor's boards are bent with it (its radius from ``curve_of``)."""
        if layout not in LAYOUTS:
            raise ValueError(f"layout must be one of {LAYOUTS}")
        if not pitch_mm or pitch_mm <= 0:
            raise ValueError("give the screen's pixel pitch (mm)")
        mon = {m.index: m for m in list_monitors()}.get(monitor)
        if mon is None:
            raise ValueError(f"no monitor {monitor}")
        scene = make_scene(mon.width, mon.height, pitch_mm, layout, monitor=mon.name, curve_mm=self.curve_of(mon.name))
        ids = {b.spec.name: {int(i) for i in b.spec.ids} for b in scene.boards}
        shared = []  # boards another screen shows too: fine while each camera sees one screen
        with self._lock:
            for other, boards in self._ids.items():
                if other == monitor or other not in self.screens:
                    continue
                for name, have in boards.items():
                    if any(mine & have for mine in ids.values()):
                        shared.append({"monitor": other, "board": name, "layout": self.screens[other]["layout"]})
            same_layout = any(sc["layout"] == layout for m, sc in self.screens.items() if m != monitor)
        # Each screen's own truth: the same layout on two monitors (other sizes) needs two scene files.
        out = paths.SCENES / f"scene_{layout}_monitor{monitor}.json" if same_layout else paths.scene(layout)
        if self.save_scenes:
            out.parent.mkdir(parents=True, exist_ok=True)
            scene.save(out)
        self._ensure_thread()
        with self._lock:
            self._order += 1
            self._ids[monitor] = ids
            self.screens[monitor] = {"monitor": monitor, "layout": layout, "pitch_mm": pitch_mm, "size_ok": None,
                                     "curve_mm": scene.curve_mm,
                                     "scene": str(out) if self.save_scenes else None, "error": "",
                                     "boards": sorted(ids), "order": self._order, "shared": shared}
            shown = dict(self.screens[monitor])
        self._commands.put(("show", monitor, scene.image(), mon))
        return shown

    @property
    def shown(self) -> dict | None:
        return self.state()

    def show_image(self, image, layout: str = "screen calibration", monitor: int | None = None) -> None:
        """Show a picture of the job's own (full screen, 1:1) on a screen showing now
        (default the main one), keeping its monitor and pitch, with no scene file."""
        main = self.state() if monitor is None else self.screens.get(monitor)
        if main is None:
            raise ValueError("show the board screen first (its monitor and pitch)")
        mon = {m.index: m for m in list_monitors()}.get(main["monitor"])
        if mon is None:
            raise ValueError(f"no monitor {main['monitor']}")
        self._ensure_thread()
        with self._lock:
            sc = self.screens.get(mon.index)
            if sc is not None:
                sc.update(layout=layout, scene=None)
                self._ids[mon.index] = {"reference": set(range(0, 17))}  # the screen calibration's board
        self._commands.put(("show", mon.index, image, mon))

    def hide(self, monitor: int | None = None) -> None:
        """Hide one screen (None: all of them)."""
        with self._lock:
            gone = list(self.screens) if monitor is None else [m for m in self.screens if m == monitor]
            for m in gone:
                self.screens.pop(m, None)
                self._ids.pop(m, None)
        if self._thread is not None:
            for m in gone:
                self._commands.put(("hide", m))

    def stop(self) -> None:
        if self._thread is not None:
            self._commands.put(("stop",))
            self._thread.join(timeout=3.0)
            self._thread = None
        with self._lock:
            self.screens.clear()
            self._ids.clear()

    def states(self) -> list[dict]:
        """Every screen showing, by monitor."""
        with self._lock:
            return [dict(self.screens[m]) for m in sorted(self.screens)]

    def state(self) -> dict | None:
        """The main screen (see the class)."""
        with self._lock:
            shown = list(self.screens.values())
        if not shown:
            return None
        ref = [x for x in shown if "reference" in x.get("boards", [])]
        return dict(max(ref or shown, key=lambda x: x["order"]))

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="ui-board-screen", daemon=True)
            self._thread.start()

    def _set(self, monitor: int, **kw) -> None:
        with self._lock:
            if monitor in self.screens:
                self.screens[monitor].update(kw)

    def _run(self) -> None:
        # The windows belong to this thread: create, update and pump them only here.
        # Each monitor has its own window, made on that monitor (a full-screen window
        # moved to another monitor keeps the old monitor's size).
        set_dpi_aware()
        open_: set[int] = set()
        while True:
            try:
                cmd = self._commands.get(timeout=0.05)
            except queue.Empty:
                cmd = None
            if cmd is not None:
                if cmd[0] == "stop":
                    break
                if cmd[0] == "hide":
                    if cmd[1] in open_:
                        cv2.destroyWindow(window_name(cmd[1]))
                        open_.discard(cmd[1])
                elif cmd[0] == "show":
                    _, monitor, picture, mon = cmd
                    name = window_name(monitor)
                    if monitor not in open_:
                        cv2.namedWindow(name, cv2.WINDOW_NORMAL)
                        cv2.moveWindow(name, mon.x + 50, mon.y + 50)
                        cv2.setWindowProperty(name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
                        open_.add(monitor)
                    cv2.imshow(name, picture)
                    # In front of other applications' windows (also ones opened later on that monitor).
                    cv2.setWindowProperty(name, cv2.WND_PROP_TOPMOST, 1)
                    for _ in range(5):
                        cv2.waitKey(30)
                    _, _, w, h = cv2.getWindowImageRect(name)
                    ok = (w, h) == (mon.width, mon.height)
                    err = "" if ok else (f"the window is {w} x {h}, not {mon.width} x {mon.height}: "
                                         "the boards are scaled and the scene file is wrong")
                    self._set(monitor, size_ok=ok, error=err)
                    self.error = err
            if open_:
                cv2.waitKey(1)
                for monitor in list(open_):
                    if cv2.getWindowProperty(window_name(monitor), cv2.WND_PROP_VISIBLE) < 1:  # closed by hand
                        open_.discard(monitor)
                        with self._lock:
                            self.screens.pop(monitor, None)
                            self._ids.pop(monitor, None)
        for monitor in open_:
            cv2.destroyWindow(window_name(monitor))
