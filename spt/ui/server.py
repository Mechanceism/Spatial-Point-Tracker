"""The UI's web server: Python's standard library only, on this PC only.

- ``GET /?key=<session key>`` sets the session cookie and shows the page; every other
  request needs that cookie (HttpOnly, SameSite=Strict), so only the browser that
  opened the program's link can watch or drive it.
- The Host header must be this server's own address (blocks DNS-rebinding pages), and
  commands (POST) must come from this page (Origin) as JSON.
- ``/events``: Server-Sent Events, the state (cameras, phone, job, board screen) and
  new log lines several times a second.
- ``/video/<camera>``: the camera's live view as MJPEG, drawn on by the current job.
- ``/api/...``: JSON commands (open / close cameras, show the board screen, start /
  stop jobs, quit).
"""

from __future__ import annotations

import json
import math
import secrets
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlsplit

from .. import paths
from ..display import LAYOUTS
from ..digitize import POINT_STYLE, clean_style
from ..project import Project, list_projects
from .hub import CameraHub, SourceSpec, list_calibrations
from ..display import Scene
from .jobs import GROUPS, JOBS, list_scenes
from .settings import Settings

STATIC = Path(__file__).parent / "static"
COOKIE = "spt_key"
DEFAULT_PORT = 8770
EVENTS_EVERY_S = 0.25
PHONE_LENSES = ("phone:main", "phone:ultrawide", "phone:telephoto")
# Shown in the job list, not yet runnable from the page (later steps of docs/UI.md).
COMING_JOBS: tuple = ()
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}


def default_webcams() -> list[dict]:
    from ..cameras import list_cameras
    return [{"name": c.name, "index": c.index} for c in list_cameras(with_modes=False)]


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _finite(obj):
    """NaN / infinity become null: the page's JSON can't hold them (one bad number
    would stop every update)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def to_json(obj) -> str:
    return json.dumps(_finite(obj), allow_nan=False)


def _text_arg(body: dict, key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ApiError(400, f"give {key}")
    return v


class UIServer:
    def __init__(self, hub: CameraHub, screen, port: int = DEFAULT_PORT, token: str | None = None,
                 webcams: Callable[[], list[dict]] = default_webcams, host: str = "127.0.0.1",
                 settings: Settings | None = None):
        self.hub = hub
        self.settings = settings or Settings()
        self.screen = screen
        if screen is not None:
            hub.screen_state = screen.state
            hub.board_screen = screen
        self.token = token or secrets.token_urlsafe(24)
        self.webcams = webcams
        self._map_cache: dict = {}  # reference map name -> (mtime, pieces, root source)
        self._bend: dict[int, dict] = {}  # monitor -> its board screen's boards bent on a curved monitor
        if self.screen is not None:  # a curved monitor's boards are shown (and measured) bent
            self.screen.curve_of = self.settings.monitor_curve
        self.stopping = threading.Event()
        self.httpd = _bind(host, port)
        self.httpd.app = self
        self.host = host
        self.port = self.httpd.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        saved = self.settings.get().get("overlay") or {}
        self.hub.overlay.update({k: bool(saved[k]) for k in ("points", "tip") if k in saved})
        self.hub.overlay.update(clean_style(saved, {k: v for k, v in self.hub.overlay.items()
                                                    if k not in ("points", "tip")}))
        last = self.settings.get().get("project")
        if last and (self.projects_root / last / "project.json").exists():
            try:
                self.hub.project = Project.load(self.projects_root / last)
            except Exception as e:  # noqa: BLE001 - a damaged file: start without it
                self.hub.log(f"project {last}: {e}")
            else:
                self._use_project_sets()

    @property
    def projects_root(self) -> Path:
        return Path(paths.PROJECTS)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?key={self.token}"

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.2)

    def start_background(self) -> threading.Thread:
        t = threading.Thread(target=self.serve_forever, name="ui-server", daemon=True)
        t.start()
        return t

    def shutdown(self) -> None:
        """Stop serving (returns once the server loop has stopped). The one who ran
        the loop then calls close_devices()."""
        if self.stopping.is_set():
            return
        self.stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    def close_devices(self) -> None:
        """Stop the job, close the cameras and the board screen."""
        self.hub.stop_job(save=False, resume=False)
        self.hub.close_all()
        if self.screen is not None:
            self.screen.stop()

    # -- what the page reads ------------------------------------------------------------
    def state(self) -> dict:
        s = self.hub.state()
        s["screen"] = self._with_bend(self.screen.state() if self.screen is not None else None)
        states = getattr(self.screen, "states", None)
        s["screens"] = [self._with_bend(x) for x in states()] if states is not None else (
            [s["screen"]] if s["screen"] else [])
        s["project"] = self.project_state()
        return s

    def _with_bend(self, sc: dict | None) -> dict | None:
        """A screen's state, with how its boards bend if its monitor is curved."""
        bend = self._bend.get(sc.get("monitor")) if sc else None
        if bend and bend["layout"] == sc.get("layout"):
            return dict(sc, curve_mm=bend["radius_mm"], bend=bend["boards"])
        return sc

    def _check_bend(self, monitor: int, layout: str, pitch_mm: float, log: bool = False) -> None:
        """On a curved monitor, how far each board shown bends out of flat: kept for the
        page, and said in the log (the boards are measured bent, so the radius must be right)."""
        from ..display import make_scene, scene_bend

        self._bend.pop(monitor, None)
        mon = next((m for m in self.screen.monitors() if m["index"] == monitor), None)
        radius = self.settings.monitor_curve(mon.get("name", "")) if mon is not None else 0.0
        if mon is None or radius <= 0 or layout not in LAYOUTS:
            return
        boards = scene_bend(make_scene(mon["width"], mon["height"], pitch_mm, layout), radius)
        self._bend[monitor] = {"layout": layout, "radius_mm": radius, "boards": boards}
        if log and any(b["level"] != "ok" for b in boards):
            self.hub.log("board screen: curved, radius {:g} mm: ".format(radius)
                         + ", ".join(f"{b['board']} {b['width_mm']:g} mm wide bends {b['sag_mm']:.2f} mm" for b in boards)
                         + ". The boards are measured bent, where they really are, so the radius must be right: "
                         "a radius 10 % off puts the bend 10 % off. Camera calibration still needs a flat screen.")

    def project_state(self) -> dict | None:
        p = self.hub.project
        if p is None:
            return None
        # Ask the job first, not holding the project's lock: a capture holds the job's lock
        # while it records into the project (both ways round would deadlock).
        job = self.hub.job
        capturing = getattr(job, "project", None) is p
        auto = bool(getattr(getattr(job, "session", None), "auto_capture", False)) if capturing else False
        touch = job.touch_state() if capturing and hasattr(job, "touch_state") else None
        reference = self.reference_state(p, capturing)
        with p.lock:
            try:
                p.transform()
                frame_error = ""
            except ValueError as e:
                frame_error = f"{e}; showing reference board coordinates until then"
            rows = p.table()
            return {"name": p.name, "folder": str(p.folder), "frame": p.frame, "frame_text": p.frame_text(),
                    "frame_error": frame_error, "current": p.current, "capturing": capturing,
                    "auto_capture": auto, "reference": reference,
                    "undo": p.undo_label(), "redo": p.redo_label(), "history_sig": [p.at, p._next_id, len(p.nodes)],
                    "groups": p.group_info(rows), "points": rows,
                    "touch": touch}

    def reference_state(self, p, capturing: bool) -> dict | None:
        """The project's reference pieces: live from a running Digitize, else its map file."""
        from .. import refmap
        from ..markermap import MarkerMap

        job = self.hub.job
        if capturing and hasattr(job, "reference_pieces"):
            live = job.reference_pieces()
            if live is not None:
                return live
        name = p.reference_map()
        if not name:
            return None
        path = Path(paths.REFERENCE_MAPS) / name
        try:
            stamp = path.stat().st_mtime
            cached = self._map_cache.get(name)
            if cached is None or cached[0] != stamp:
                m = MarkerMap.load(path)
                cached = self._map_cache[name] = (stamp, refmap.pieces_info(m), m.extras.get("root_source", "printed"))
        except (OSError, ValueError, KeyError):
            return {"map": name, "missing": True, "pieces": [], "seen": [], "live": False}
        return {"map": name, "source": cached[2], "live": False, "learning": False, "pieces": cached[1], "seen": []}

    def _set_command(self, what: str, body: dict) -> dict:
        """Boards / markers made here (sets): include one, leave it out, import its JSON,
        or make it again on free IDs."""
        from .. import prints

        hub = self.hub
        try:
            if what == "import":
                name, lines = prints.import_set(_text_arg(body, "text"), str(body.get("filename") or ""))
            elif what == "renumber":
                out, lines = prints.renumber(_text_arg(body, "name"))
                name = out.stem
            else:
                name = _text_arg(body, "name")
                lines = prints.include(name) if what == "include" else prints.leave_out(name)
        except (OSError, TypeError, KeyError, ValueError) as e:
            raise ApiError(400, str(e)) from e
        if what != "leave":
            lines += self._map_holds(name)
        lines += self._job_note()
        for ln in lines:
            hub.log(f"sets: {ln}")
        self._remember_sets()
        return {"name": name, "lines": lines}

    def _job_note(self) -> list[str]:
        job = self.hub.job
        if job is not None and job.name in ("digitize", "map-reference"):
            return ["the running job keeps the sets it started with (included or left out since): "
                    "Stop and Start it to use the change"]
        return []

    def _remember_sets(self) -> None:
        """The open project keeps the sets included now (they are included when it opens)."""
        from .. import prints

        p = self.hub.project
        if p is not None:  # a set of its own whose file is missing stays listed (imported again: used again)
            gone = [n for n in p.sets if not prints.has_set(n)]
            p.set_sets(prints.included_sets() + gone)

    def _use_project_sets(self) -> None:
        """A project opened: its sets included, the others left out."""
        from .. import prints

        p = self.hub.project
        before = prints.included_sets()
        lines = prints.use_sets(p.sets)
        for ln in lines:
            self.hub.log(f"sets ({p.name}): {ln}")
        if prints.included_sets() != before:
            for ln in self._job_note():
                self.hub.log(f"sets: {ln}")
        missing = [n for n in p.sets if n not in prints.included_sets()]
        if missing:
            self.hub.log(f"sets ({p.name}): not in use: {', '.join(missing)} (File, Import set brings a set back)")

    def _map_holds(self, name: str) -> list[str]:
        """A warning if the open project's map has pieces with a set's IDs already
        (learned from another print with the same IDs?)."""
        from .. import prints
        from ..markermap import MarkerMap

        p = self.hub.project
        ref = p.reference_map() if p is not None else None
        if not ref:
            return []
        try:
            m = MarkerMap.load(Path(paths.REFERENCE_MAPS) / ref)
        except (OSError, ValueError, KeyError):
            return []
        d = prints.load_set(name)
        sizes = {int(k): float(v) for k, v in d.get("sizes_mm", {}).items()}
        held = []
        for k, e in m.elements.items():
            if e.kind == "marker" and int(k[1:]) in sizes and abs(e.size - sizes[int(k[1:])]) > 0.01:
                held.append(int(k[1:]))
            elif e.kind == "group":
                held += [i for i in e.group["ids"] if i in sizes and abs(e.size - sizes[i]) > 0.01]
        boards = {b["name"] for b in d.get("boards", [])}
        held_boards = [k[2:] for k in m.elements if k.startswith("b:") and k[2:] in boards]
        out = []
        if held:
            out.append(f"warning: the project's map {ref} has markers {prints._id_text(held)} of another size: "
                       "learned from another print with these IDs? Remove them from the reference first")
        if held_boards:
            out.append(f"note: the project's map {ref} has {', '.join(held_boards)} already: check it is this print")
        return out

    def options(self) -> dict:
        try:
            webcams = self.webcams()
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"listing webcams: {e}")
            webcams = []
        from .. import prints

        monitors = self.screen.monitors() if self.screen is not None else []
        for m in monitors:
            m["curve_mm"] = self.settings.monitor_curve(m.get("name", ""))
        return {
            "prints": prints.list_prints(),
            "papers": list(prints.PAPERS),
            "paper_mm": prints.PAPERS,
            "board_layouts": list(prints.BOARD_LAYOUTS),
            "next_marker_id": prints.next_marker_id(),
            "sets": prints.list_sets(),
            "calibrations": list_calibrations(),
            "webcams": webcams,
            "phone_lenses": list(PHONE_LENSES),
            "monitors": monitors,
            "layouts": list(LAYOUTS),
            "projects": list_projects(self.projects_root),
            "job_groups": list(GROUPS),
            "scenes": self.scene_boards(),
            "ref_maps": self.ref_maps(),
            "jobs": [{"name": j.name, "title": j.title, "group": j.group, "description": j.description,
                      "screen_layout": j.screen_layout, "ready": True, "fields": j.fields()} for j in JOBS.values()]
                    + [{"name": n, "title": t, "group": "General use", "description": "", "ready": False}
                       for n, t in COMING_JOBS],
        }

    @staticmethod
    def ref_maps() -> list[dict]:
        """The saved reference maps, newest first: path, name, pieces."""
        from .. import refmap
        from ..markermap import MarkerMap

        out = []
        for p in refmap.list_maps()[::-1]:
            try:
                m = MarkerMap.load(p)
            except Exception:  # noqa: BLE001 - an unreadable file: leave it out
                continue
            out.append({"path": str(p), "name": m.name, "pieces": len(m.elements),
                        "list": ", ".join(refmap.piece_name(k) for k in sorted(m.elements))})
        return out

    @staticmethod
    def scene_boards() -> dict:
        """Each saved board screen scene: its layout and reference board square size."""
        out = {}
        for p in list_scenes():
            try:
                ref = Scene.load(p).board("reference")
            except Exception:  # noqa: BLE001 - an unreadable file: leave it out
                continue
            out[str(p)] = {"layout": p.stem.removeprefix("scene_"),
                           "ref_square_mm": round(ref.spec.square_mm, 3) if ref else None}
        return out

    # -- commands ------------------------------------------------------------------------
    def command(self, path: str, body: dict) -> dict:
        hub = self.hub
        if path == "/api/camera/open":
            spec = SourceSpec.from_json(body)
            src = hub.open(spec)
            self.settings.camera_opened({"calib": spec.calib, "camera": spec.camera})
            return {"opened": src.key}
        if path == "/api/camera/close":
            try:
                src = hub.close(str(body.get("key")))
            except KeyError:
                raise ApiError(404, f"no open camera {body.get('key')}") from None
            if src.spec is not None:
                self.settings.camera_closed({"calib": src.spec.calib, "camera": src.spec.camera})
            return {}
        if path == "/api/screen/show":
            if self.screen is None:
                raise ApiError(400, "no board screen")
            try:
                monitor, pitch = int(body["monitor"]), float(body["pitch_mm"])
            except (KeyError, TypeError, ValueError):
                raise ApiError(400, "give monitor and pitch_mm") from None
            shown = self.screen.show(monitor, str(body.get("layout", "measure")), pitch)
            self.settings.screen_shown(monitor, shown["layout"], pitch)
            hub.log(f"board screen: layout {shown['layout']} on monitor {monitor}"
                    + (f", scene {shown['scene']}" if shown.get("scene") else ""))
            self._check_bend(monitor, shown["layout"], pitch, log=True)
            for sh in shown.get("shared") or []:
                hub.log(f"WARNING: monitor {sh['monitor']} shows the {sh['board']} board too ({sh['layout']} layout): "
                        "the same markers on two screens. Fine while each camera sees only one screen; a camera "
                        "seeing both is confused. Jobs on automatic use the latest screen showing the reference "
                        f"board (monitor {monitor} now); pick another screen's scene in a job's reference board "
                        "setting for a camera that sees that one.")
            return {"screen": shown}
        if path == "/api/screen/curve":
            # A curved monitor: its radius (mm, 0 = flat), kept per monitor.
            if self.screen is None:
                raise ApiError(400, "no board screen")
            try:
                monitor, radius = int(body["monitor"]), float(body.get("radius_mm") or 0.0)
            except (KeyError, TypeError, ValueError):
                raise ApiError(400, "give monitor and radius_mm") from None
            if not math.isfinite(radius) or radius < 0 or 0 < radius < 300:
                raise ApiError(400, "curve radius: 0 (flat) or 300 mm and up (an 1800R screen: 1800)")
            mon = next((m for m in self.screen.monitors() if m["index"] == monitor), None)
            if mon is None:
                raise ApiError(404, f"no monitor {monitor}")
            self.settings.set_monitor_curve(mon.get("name", ""), radius)
            hub.log(f"monitor {monitor}: " + (f"curved, radius {radius:g} mm" if radius else "flat"))
            states = getattr(self.screen, "states", lambda: [self.screen.state()] if self.screen.state() else [])
            sc = next((x for x in states() if x.get("monitor") == monitor), None)
            self._bend.pop(monitor, None)
            if sc:  # shown again: its scene (the boards' bend) follows the radius
                self.screen.show(monitor, sc["layout"], sc["pitch_mm"])
                self._check_bend(monitor, sc["layout"], sc["pitch_mm"], log=True)
            return {}
        if path in ("/api/prints/board", "/api/prints/markers"):
            from .. import prints

            try:
                if path.endswith("board"):
                    out, lines = prints.make_board(str(body.get("layout")), body.get("square_mm"),
                                                   str(body.get("paper") or "letter"), body.get("columns"),
                                                   body.get("rows"), body.get("marker_mm"))
                else:
                    sizes = body.get("sizes")
                    if not isinstance(sizes, list):
                        raise ValueError("sizes: a list of marker sizes (mm)")
                    out, lines = prints.make_markers(sizes, body.get("pages") or 1, str(body.get("paper") or "letter"))
            except (TypeError, ValueError) as e:
                raise ApiError(400, str(e)) from e
            for ln in lines:
                hub.log(f"print: {ln}")
            self._remember_sets()  # a new board / markers: a set, included
            return {"path": out.relative_to(prints.print_root()).as_posix(), "lines": lines}
        if path in ("/api/sets/include", "/api/sets/leave", "/api/sets/import", "/api/sets/renumber"):
            return self._set_command(path.rsplit("/", 1)[1], body)
        if path == "/api/overlay":
            for key in ("points", "tip"):
                if key in body:
                    hub.overlay[key] = bool(body[key])
            if body.get("reset_style"):
                hub.overlay.update(POINT_STYLE)
            hub.overlay.update(clean_style(body, {k: v for k, v in hub.overlay.items() if k not in ("points", "tip")}))
            self.settings.overlay_set(hub.overlay)
            return {"overlay": dict(hub.overlay)}
        if path == "/api/screen/hide":
            # One screen (monitor given) or all of them.
            if self.screen is not None:
                monitor = body.get("monitor")
                if monitor is None:
                    self.screen.hide()
                    hub.log("board screens hidden")
                else:
                    try:
                        monitor = int(monitor)
                    except (TypeError, ValueError):
                        raise ApiError(400, "monitor: a number") from None
                    self.screen.hide(monitor)
                    hub.log(f"board screen on monitor {monitor} hidden")
            return {}
        if path == "/api/job/start":
            cls = JOBS.get(str(body.get("name")))
            if cls is None:
                raise ApiError(400, f"no job {body.get('name')}")
            options = body.get("options") or {}
            hub.start_job(cls(options))
            self.settings.job_started(cls.name, options)
            return {}
        if path == "/api/job/stop":
            if hub.job is not None and not getattr(hub.job, "can_stop", True) and hub.idle_job is not None:
                raise ApiError(400, f"{hub.job.title} runs whenever no other job does: start another job instead")
            return {"lines": hub.stop_job(save=bool(body.get("save")))}
        if path == "/api/job/action":
            job = hub.job
            if job is None:
                raise ApiError(400, "no job running")
            lines = job.action(str(body.get("action")))
            for line in lines:
                hub.log(f"{job.name}: {line}")
            return {"lines": lines}
        if path.startswith("/api/project/"):
            return self.project_command(path[len("/api/project/"):], body)
        if path == "/api/shutdown":
            hub.log("quitting")
            threading.Thread(target=self.shutdown, name="ui-shutdown", daemon=True).start()
            return {}
        raise ApiError(404, f"no command {path}")

    def piece_edit(self, p: Project, op: str, arg, remember: bool = False) -> list[str]:
        """Change the project's reference pieces (``refmap.edit_reference``): in the
        running Digitize, else in the map file. A new origin moves the project's points
        with it. ``remember``: an undo step (its opposite worked out first)."""
        from .. import refmap

        hub = self.hub
        job = hub.job
        live = (getattr(job, "project", None) is p and hasattr(job, "edit_pieces")
                and getattr(job.session, "ref_map", None) is not None)
        name = p.reference_map()
        try:
            if not live and not name:
                raise ApiError(400, "the project has no reference map")
            path = Path(paths.REFERENCE_MAPS) / str(name)
            m = job.session.ref_map if live else refmap.MarkerMap.load(path)
            undo = self._opposite(m, op, arg) if remember else None
            shift = refmap.origin_transform(m, arg) if op == "origin" else None
            lines = job.edit_pieces(op, arg) if live else refmap.edit_map_file(path, op, arg)
        except ValueError as e:
            raise ApiError(400, str(e)) from e
        if shift is not None:  # the project's points move into the new frame with the map
            with p.quietly():
                n = p.reframe(*shift)
            lines.append(f"{n} measured point position(s) of {p.name} moved into the new frame "
                         "(they stay where they are)")
        if not live:  # (a running job logs its own lines)
            for ln in lines:
                hub.log(f"project {p.name} ({name}): {ln}")
        elif shift is not None:
            hub.log(f"project {p.name}: {lines[-1]}")
        if undo is not None:
            label = {"remove": "remove {}", "restore": "add back {}", "group": "group {}", "ungroup": "ungroup {}",
                     "origin": "make {} the origin"}[op].format(
                ", ".join(refmap.piece_name(k) for k in arg) if op == "group" else refmap.piece_name(arg))
            p.remember_piece_edit(label, (op, arg), undo)
        return lines

    @staticmethod
    def _opposite(m, op: str, arg) -> tuple:
        """The piece change that undoes ``op`` on the map ``m`` (as it is before it)."""
        from .. import refmap

        if op == "remove":
            return ("restore", arg)
        if op == "restore":
            return ("remove", arg)
        if op == "origin":
            return ("origin", refmap.origin(m))
        if op == "group":
            return ("ungroup", refmap.group_key([int(k[1:]) for k in arg]))
        if op == "ungroup":
            e = m.elements.get(arg)
            if e is None or e.kind != "group":
                raise ValueError(f"{refmap.piece_name(arg)} is not a group in the reference")
            return ("group", [f"m{i}" for i in e.group["ids"] if i not in e.group.get("out", [])])
        raise ValueError(f"no such change: {op}")

    def project_command(self, what: str, body: dict) -> dict:
        """/api/project/<what>: new, open, close, import, add, remove, rename, select, frame, export."""
        hub = self.hub
        if what == "new":
            p = Project.create(_text_arg(body, "name"), self.projects_root)
            hub.project = p
            self.settings.project_opened(p.name)
            hub.log(f"project {p.name}: created ({p.folder})")
            self._remember_sets()  # the sets included now are its sets
            return {}
        if what == "open":
            name = _text_arg(body, "name")
            if name not in list_projects(self.projects_root):
                raise ApiError(404, f"no project {name}")
            hub.project = Project.load(self.projects_root / name)
            self.settings.project_opened(name)
            hub.log(f"project {name}: opened")
            self._use_project_sets()
            return {}
        if what == "close":
            hub.project = None
            self.settings.project_opened(None)
            return {}
        p = hub.project
        if p is None:
            raise ApiError(400, "no project open")
        if what == "import":
            added = p.import_csv(_text_arg(body, "csv"))
            hub.log(f"project {p.name}: imported {len(added)} points" + (f" ({', '.join(added[:6])}"
                                                                          + (", ..." if len(added) > 6 else "") + ")" if added else ""))
            return {"added": added}
        if what == "add":
            name = body.get("name")
            if isinstance(name, str) and name.strip():  # a named point to capture later (API, lists)
                p.add_point(name, str(body.get("group") or ""))
                return {}
            # The page's Add point: a new point where the wand's tip is now.
            job = hub.job
            if job is None or not hasattr(job, "add_here") or getattr(job, "project", None) is not p:
                raise ApiError(400, "start Digitize: Add point records where the wand's tip is")
            return {"lines": job.add_here()}
        if what == "remove":
            names = body.get("names")
            if isinstance(names, list) and names and all(isinstance(n, str) for n in names):
                p.remove_points(names)
            else:
                p.remove_point(_text_arg(body, "name"))
            return {}
        if what == "set":
            try:
                value = float(body.get("value"))
            except (TypeError, ValueError):
                raise ApiError(400, "type a number") from None
            p.set_coordinate(_text_arg(body, "name"), _text_arg(body, "axis"), value)
            return {}
        if what == "rename":
            p.rename_point(_text_arg(body, "name"), _text_arg(body, "new"))
            return {}
        if what == "visible":
            names = body.get("names")
            if isinstance(names, list) and names and all(isinstance(n, str) for n in names):
                p.set_hidden(names, not body.get("visible", True))  # a group's eye
            else:
                p.set_hidden(_text_arg(body, "name"), not body.get("visible", True))
            return {}
        if what == "select":
            p.select(body.get("name") or None)
            return {}
        if what == "selection":  # the points selected on the page (Ctrl / Shift click): drawn pink, not saved
            names = body.get("names") or []
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ApiError(400, "names: a list of point names")
            hub.selected_points = frozenset(names)
            return {}
        if what in ("group", "move"):  # points: put in a group (or out: group ""), or moved as one piece
            names = body.get("names")
            if body.get("of"):  # every point of a group
                names = [x.name for x in p.points if x.group == _text_arg(body, "of")]
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names) or not names:
                raise ApiError(400, "names: the points (select them first)")
            if what == "group":
                group = body.get("group")
                group = p.new_group_name() if group is None else str(group)
                return {"group": p.set_group(names, group)}
            if body.get("from") is not None or body.get("to") is not None:  # from a point / place to another
                a, b = p.place(body.get("from")), p.place(body.get("to"))
                return {"moved": p.move_points(names, (b - a).tolist())}
            try:
                offset = [float(v or 0) for v in body.get("offset") or (0, 0, 0)]
                degrees = float(body.get("degrees") or 0)
            except (TypeError, ValueError):
                raise ApiError(400, "type numbers for the move") from None
            return {"moved": p.move_points(names, offset, str(body.get("axis") or "z"), degrees)}
        if what == "grab":  # move points with the wand (Digitize): start, drop, cancel
            job = hub.job
            if job is None or not hasattr(job, "grab") or getattr(job, "project", None) is not p:
                raise ApiError(400, "start Digitize: the points follow the wand while it runs")
            op = str(body.get("op") or "")
            names = body.get("names")
            if body.get("of"):
                names = [x.name for x in p.points if x.group == _text_arg(body, "of")]
            if op == "start" and (not isinstance(names, list) or not names
                                  or not all(isinstance(n, str) for n in names)):
                raise ApiError(400, "names: the points (select them first)")
            lines = job.grab(op, names, bool(body.get("rotate", True)), bool(body.get("translate", True)))
            for ln in lines:
                hub.log(f"digitize: {ln}")
            return {"lines": lines}
        if what == "touch":  # a derive tool fed by touches with the wand (Digitize)
            job = hub.job
            if job is None or not hasattr(job, "touch_tool") or getattr(job, "project", None) is not p:
                raise ApiError(400, "start Digitize: the tool is fed by touching the spots with the wand")
            lines = job.touch_tool(str(body.get("op") or ""), body.get("kind") if isinstance(body.get("kind"), str) else None)
            for ln in lines:
                hub.log(f"digitize: {ln}")
            return {"lines": lines}
        if what == "derive":  # derived points from the points given (project.DERIVE_TOOLS)
            names = body.get("names")
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ApiError(400, "names: the points (select them first)")
            made = p.derive(_text_arg(body, "kind"), names, body.get("name") if isinstance(body.get("name"), str) else None,
                            keep=bool(body.get("keep", True)))
            rows = {r["name"]: r for r in p.table()}
            for name in made:
                hub.log(f"project {p.name}: {name} = {rows[name]['confidence']['detail']}")
            return {"names": made}
        if what == "plane_box":  # a flat plane's bounding box from points, or none (names: [])
            names = body.get("names") or []
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ApiError(400, "names: the box's points")
            name = _text_arg(body, "name")
            p.set_plane_box(name, names)
            row = next(r for r in p.table() if r["name"] == name)
            hub.log(f"project {p.name}: {name} = {row['confidence']['detail'] if row['confidence'] else ''}")
            return {}
        if what == "rename_group":
            p.rename_group(_text_arg(body, "group"), _text_arg(body, "new"))
            return {}
        if what == "line":  # a group made a line (direct / spline) or a plain group again
            kind = body.get("line")
            p.set_line(_text_arg(body, "group"), str(kind) if kind else None)
            return {}
        if what == "tangent":  # a point's tangent size in a spline group
            try:
                size = float(body.get("size"))
            except (TypeError, ValueError):
                raise ApiError(400, "type a number") from None
            p.set_tangent(_text_arg(body, "group"), _text_arg(body, "name"), size)
            return {}
        if what == "order":  # the list's order: dragged rows or a group, up / down
            names, groups = body.get("names") or [], body.get("groups") or []
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names)                     or not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
                raise ApiError(400, "names / groups: lists of names")
            to = body.get("to") if isinstance(body.get("to"), str) else None
            group = body.get("group") if isinstance(body.get("group"), str) else None
            after = bool(body.get("after"))
            if body.get("step") is not None:
                try:
                    step = int(body.get("step"))
                except (TypeError, ValueError):
                    raise ApiError(400, "step: -1 (up) or +1 (down)") from None
                return {"changed": p.nudge(names, groups, step)}
            if body.get("of"):
                return {"changed": p.move_group(_text_arg(body, "of"), to, after,
                                                body.get("to_group") if isinstance(body.get("to_group"), str) else None)}
            if not names:
                raise ApiError(400, "names: the points (select them first)")
            return {"changed": p.move_rows(names, to, after, group)}
        if what in ("piece_remove", "piece_restore", "piece_group", "piece_ungroup", "piece_origin"):
            op = {"piece_remove": "remove", "piece_restore": "restore", "piece_group": "group",
                  "piece_ungroup": "ungroup", "piece_origin": "origin"}[what]
            if op == "group":
                arg = body.get("keys")
                if not isinstance(arg, list) or not all(isinstance(k, str) for k in arg):
                    raise ApiError(400, "keys: a list of piece keys")
            else:
                arg = _text_arg(body, "key")
            return {"lines": self.piece_edit(p, op, arg, remember=True)}
        if what == "history":  # the undo tree (History window); "to": jump to that edit
            if body.get("to") is not None:
                try:
                    to = int(body.get("to"))
                except (TypeError, ValueError):
                    raise ApiError(400, "to: an edit's id") from None
                try:
                    steps = p.jump(to, lambda op, arg: self.piece_edit(p, op, arg))
                except ValueError as e:
                    raise ApiError(400, f"can't go there: {e}") from e
                hub.log(f"project {p.name}: history: " + ("; ".join(steps) if steps else "already there"))
            return p.history_tree()
        if what in ("undo", "redo"):
            try:
                label = (p.undo if what == "undo" else p.redo)(lambda op, arg: self.piece_edit(p, op, arg))
            except ValueError as e:
                raise ApiError(400, f"can't {what}: {e}") from e
            if label is None:
                raise ApiError(400, f"nothing to {what}")
            hub.log(f"project {p.name}: {what} {label}")
            return {"label": label}
        if what == "frame":
            if body.get("origin"):
                p.set_frame(_text_arg(body, "origin"), _text_arg(body, "x"), _text_arg(body, "xy"))
            else:
                p.set_frame(None)
            hub.log(f"project {p.name}: frame {p.frame_text()}")
            return {}
        if what == "export":
            out = p.export_csv()
            hub.log(f"project {p.name}: exported {out}")
            return {"path": str(out)}
        raise ApiError(404, f"no project command {what}")


def _bind(host: str, port: int) -> ThreadingHTTPServer:
    """The first free port from `port` (0: any free port)."""
    last = None
    for p in ([0] if port == 0 else range(port, port + 10)):
        try:
            httpd = ThreadingHTTPServer((host, p), Handler)
            httpd.daemon_threads = True
            return httpd
        except OSError as e:
            last = e
    raise OSError(f"no free port from {port}: {last}")


class Handler(BaseHTTPRequestHandler):
    server_version = "SPT"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> UIServer:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format, *args):  # noqa: A002 - quiet: the page has its own log
        pass

    # -- checks ---------------------------------------------------------------------------
    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.app.allowed_hosts

    def _cookie_ok(self) -> bool:
        raw = self.headers.get("Cookie")
        if not raw:
            return False
        try:
            c = cookies.SimpleCookie(raw)
        except cookies.CookieError:
            return False
        return COOKIE in c and secrets.compare_digest(c[COOKIE].value, self.app.token)

    # -- replies --------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, to_json(obj).encode(), "application/json")

    def _text(self, status: int, text: str) -> None:
        self._send(status, text.encode(), "text/plain; charset=utf-8")

    # -- GET ------------------------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._text(403, "wrong host")
        url = urlsplit(self.path)
        path = url.path
        if path == "/":
            key = parse_qs(url.query).get("key", [None])[0]
            if key is not None:
                if not secrets.compare_digest(key, self.app.token):
                    return self._text(403, "wrong key: open the link the program printed")
                # Key -> cookie, then reload without the key in the address bar.
                return self._send(303, b"", "text/plain", {
                    "Location": "/",
                    "Set-Cookie": f"{COOKIE}={self.app.token}; Path=/; HttpOnly; SameSite=Strict"})
            if not self._cookie_ok():
                return self._text(403, "open the link the program printed (python -m spt ui)")
            return self._static("index.html")
        if not self._cookie_ok():
            return self._text(403, "not allowed")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/api/state":
            return self._json(200, self.app.state())
        if path == "/api/options":
            return self._json(200, self.app.options())
        if path == "/api/settings":
            return self._json(200, self.app.settings.get())
        if path == "/api/download":
            return self._download(parse_qs(url.query).get("path", [""])[0])
        if path == "/events":
            return self._events()
        if path.startswith("/video/"):
            return self._video(unquote(path[len("/video/"):]))  # phone keys have a colon
        return self._text(404, "not found")

    def _static(self, name: str) -> None:
        # Only files directly in the static folder, by name.
        allowed = {p.name: p for p in STATIC.iterdir() if p.is_file()} if STATIC.is_dir() else {}
        p = allowed.get(name)
        if p is None or p.suffix not in CONTENT_TYPES:
            return self._text(404, "not found")
        headers = {}
        if p.suffix == ".html":
            headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; "
                                                  "style-src 'self'; script-src 'self'; connect-src 'self'")
        self._send(200, p.read_bytes(), CONTENT_TYPES[p.suffix], headers)

    def _download(self, rel: str) -> None:
        """A file under output/print, as a download (Boards window)."""
        from .. import prints

        try:
            p = prints.download_path(rel)
        except (FileNotFoundError, ValueError, OSError):
            return self._text(404, "no such file")
        safe = "".join(ch for ch in p.name if ch.isalnum() or ch in "._-") or "download"
        self._send(200, p.read_bytes(), prints.DOWNLOAD_SUFFIXES[p.suffix.lower()],
                   {"Content-Disposition": f'attachment; filename="{safe}"'})

    def _stream_headers(self, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _events(self) -> None:
        app = self.app
        self._stream_headers("text/event-stream")
        last_log = 0
        try:
            while not app.stopping.is_set():
                log = app.hub.log_since(last_log)
                if log:
                    last_log = log[-1]["id"]
                msg = to_json({"state": app.state(), "log": log, "t": time.time()})
                self.wfile.write(f"data: {msg}\n\n".encode())
                self.wfile.flush()
                app.stopping.wait(EVENTS_EVERY_S)
            self.wfile.write(b"event: bye\ndata: {}\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass

    def _video(self, key: str) -> None:
        app = self.app
        src = app.hub.sources.get(key)
        if src is None:
            return self._text(404, "no such camera")
        self._stream_headers("multipart/x-mixed-replace; boundary=frame")
        with src.cond:
            src.viewers += 1
        try:
            number = 0
            while src.running and not app.stopping.is_set():
                jpeg, n = app.hub.wait_jpeg(src, number, timeout=1.0)
                if jpeg is None or n == number:
                    continue
                number = n
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            with src.cond:
                src.viewers -= 1

    # -- POST -----------------------------------------------------------------------------
    def do_POST(self):  # noqa: N802
        if not self._host_ok():
            return self._text(403, "wrong host")
        if self.headers.get("Origin") not in self.app.allowed_origins:
            return self._text(403, "commands only from the SPT page")
        if not self._cookie_ok():
            return self._text(403, "not allowed")
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._text(415, "send JSON")
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._text(400, "bad length")
        if n > 1_000_000:
            return self._text(413, "too large")
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("send a JSON object")
        except ValueError as e:
            return self._json(400, {"error": f"bad JSON: {e}"})
        path = urlsplit(self.path).path
        try:
            return self._json(200, {"ok": True, **self.app.command(path, body)})
        except ApiError as e:
            return self._json(e.status, {"error": str(e)})
        except (ValueError, KeyError, TimeoutError) as e:
            self.app.hub.log(f"{path}: {e}")
            return self._json(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self.app.hub.log(f"{path}: {type(e).__name__}: {e}")
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})


def run(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    """`python -m spt ui`: serve until Quit on the page or Ctrl+C."""
    import webbrowser

    from ..cli import _beep
    from .screen import BoardScreen

    hub = CameraHub(beep=_beep)
    server = UIServer(hub, BoardScreen(), port=port)
    hub.log("SPT UI started")
    hub.idle_job = JOBS["preview"]  # markers shown whenever no other job runs
    hub.resume_idle()
    print(f"SPT UI: {server.url}")
    print("Open that link (it carries this run's key). Quit on the page or Ctrl+C here to stop.")
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopping...")
        server.stopping.set()
        server.httpd.server_close()
    finally:
        server.close_devices()
    return 0
