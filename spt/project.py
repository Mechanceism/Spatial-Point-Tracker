"""Projects: a named list of points to capture, their captures, and the coordinate
frame the results are given in.

A project is a folder ``output/projects/<name>/`` with ``project.json``; the raw
digitize logs of its sessions go next to it. Captures are stored as measured, in the
reference board's frame (mm), so nothing is lost if the frame definition changes.
**The reference board must not move relative to the object between captures** (a
moved board is a different frame).

The project's frame is either the reference board's, or a **3-point frame** set
from three captured points (3-2-1): ``origin``; ``x``: a point along +x; ``xy``: a
point in the x-y plane on the +y side. Then z = x cross (xy - origin), right-handed.

Point lists are CSV with a header: ``name`` (required), ``group``, and ``x``, ``y``,
``z`` (optional nominal position in the project frame, mm). Other programs give
their point lists in this form.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import lines, paths

FORMAT = 1
# Derive tools -> points needed (an intersection: exactly four; a projection: a plane
# point and one point or more). An axis tool makes a direct line group.
DERIVE_TOOLS = {"midpoint": 2, "circle": 3, "sphere": 4, "circle axis": 3, "axis": 2, "plane": 3,
                "intersection": 4, "projection": 2}
UNDO_LIMIT = 200  # edits kept for Undo, per project (while the program runs)


@dataclass
class Capture:
    xyz: list[float]  # reference frame, mm (the ball centre for a ball tip)
    spread_mm: float
    frames: int
    time: str
    camera: str = ""
    probe: str = ""
    tip: str = ""  # "ball r5" / "sharp"
    session: str = ""  # the digitize log it came from
    ref_square_mm: float | None = None  # the reference board's square size it was measured with
    frame: str = "reference"  # measured from: "reference" (the board) or "camera: <camera name>"
    pending: bool = False  # taken without the board in view: camera coordinates, waiting to be joined
    joined: bool = False  # was pending, joined when the board came back (the camera assumed still)
    ref_map: str | None = None  # the reference map it was measured with (file name), if any

    def to_json(self) -> dict:
        return dict(self.__dict__)

    @property
    def usable(self) -> bool:
        return not self.pending and bool(np.all(np.isfinite(self.xyz)))


def confidence(c: Capture) -> dict:
    """How far to trust a capture, for the list: a level (high / medium / low / typed),
    a short text and the details. The spread is the RMS scatter of the tip over the
    frames averaged: repeatability, not the whole error."""
    if c.tip == "manual":
        return {"level": "typed", "text": "typed", "detail": "typed in by hand"}
    level = "high" if c.spread_mm <= 0.5 else "medium" if c.spread_mm <= 1.5 else "low"
    if c.frames < 3:
        level = "low"
    detail = f"{c.frames} frames, tip scatter {c.spread_mm:.2f} mm RMS"
    if c.joined:
        level = "low" if level == "low" else "medium"
        detail += "; taken without the board, joined when it came back (the camera assumed still)"
    elif c.frame.startswith("camera:"):
        detail += "; measured from the camera"
    if c.session == "moved":
        detail += "; moved by hand with its group (Undo or an older capture brings it back)"
    return {"level": level, "text": f"\u00b1{c.spread_mm:.2f} mm", "detail": detail}


@dataclass
class Point:
    name: str
    group: str = ""
    nominal: list[float] | None = None  # in the project frame, mm
    captures: list[Capture] = field(default_factory=list)
    hidden: bool = False  # left out of the camera views' overlay (the eye in the list)
    # A derived point (spt.fits): {"kind": a fits.KINDS kind, "from": [point names], its
    # settings (length_mm, end, extend_mm)}; where it is follows those points
    # (Project.refresh_derived), it has no captures. Made without keeping the points used,
    # it has "at" (where it is, measured frame), "info" (the fit) and "used" (where those
    # points were) and stays where it is.
    derived: dict | None = None
    _dxyz: np.ndarray | None = field(default=None, repr=False, compare=False)  # where it is now (measured frame)
    _dinfo: dict = field(default_factory=dict, repr=False, compare=False)  # the fit, or why it can't be made

    @property
    def capture(self) -> Capture | None:
        """The capture used: the latest usable one (a re-capture replaces what is used)."""
        return next((c for c in reversed(self.captures) if c.usable), None)

    @property
    def xyz(self) -> np.ndarray | None:
        if self.derived is not None:
            return self._dxyz
        c = self.capture
        return None if c is None else np.asarray(c.xyz, float)

    @property
    def waiting(self) -> Capture | None:
        """The latest capture waiting for the board, if any."""
        return next((c for c in reversed(self.captures) if c.pending), None)

    def to_json(self) -> dict:
        d = {"name": self.name, "group": self.group, "nominal": self.nominal, "hidden": self.hidden,
             "captures": [c.to_json() for c in self.captures]}
        if self.derived is not None:
            d["derived"] = json.loads(json.dumps(self.derived))
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Point":
        der = d.get("derived")
        return cls(d["name"], d.get("group", ""), d.get("nominal"),
                   [Capture(**c) for c in d.get("captures", [])], bool(d.get("hidden", False)),
                   json.loads(json.dumps(der)) if der else None)


def frame_from_points(origin: np.ndarray, x_point: np.ndarray, xy_point: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(R, o): q = R @ (p - o) in the frame set by an origin, a point along +x and a
    point in the x-y plane on the +y side."""
    x = np.asarray(x_point, float) - origin
    v = np.asarray(xy_point, float) - origin
    if np.linalg.norm(x) < 1.0:
        raise ValueError("the +x point is too close to the origin")
    x = x / np.linalg.norm(x)
    z = np.cross(x, v)
    if np.linalg.norm(z) < 1e-3 * np.linalg.norm(v) or np.linalg.norm(v) < 1.0:
        raise ValueError("the x-y plane point is on the x axis: pick one off it")
    z = z / np.linalg.norm(z)
    y = np.cross(z, x)
    return np.vstack([x, y, z]), np.asarray(origin, float)


def safe_project_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9 _.-]", "", name).strip().strip(".")
    if not name:
        raise ValueError("give the project a name (letters, digits, space, - _ .)")
    return name


class Project:
    def __init__(self, folder: str | Path, name: str | None = None):
        self.folder = Path(folder)
        self.name = name or self.folder.name
        self.points: list[Point] = []
        self.frame: dict | None = None  # {"origin": name, "x": name, "xy": name}; None = reference board
        self.current: str | None = None  # the point to capture next
        self.ref_map: str | None = None  # the reference map the project measures from (file name)
        self.sets: list[str] = []  # the board / marker sets it uses (prints.py): included when it opens
        # What a group is besides a group (spt.lines): {group: {"line": "direct" / "spline",
        # "tangents": {point: size}}}; a group not in it is a plain group.
        self.groups: dict[str, dict] = {}
        self.lock = threading.RLock()
        # Undo / Redo / History: a tree of edits, kept while the program runs. Each node is
        # an edit of the point list (the state before and after it) or a change of the
        # reference pieces (the change and its opposite, which the UI server runs), made
        # from its parent. An edit after an undo starts a branch; the old one stays.
        self.nodes: dict[int, dict] = {0: {"id": 0, "parent": None, "label": "opened", "kind": "root",
                                           "time": time.strftime("%H:%M:%S"), "last": None}}
        self.at = 0  # the node the project is at now
        self._next_id = 1
        self._quiet = 0

    # -- files ---------------------------------------------------------------------------------
    @property
    def file(self) -> Path:
        return self.folder / "project.json"

    @classmethod
    def create(cls, name: str, root: str | Path | None = None) -> "Project":
        name = safe_project_name(name)
        folder = Path(root or paths.PROJECTS) / name
        if (folder / "project.json").exists():
            raise ValueError(f"a project named {name} exists already")
        p = cls(folder, name)
        p.save()
        return p

    @classmethod
    def load(cls, folder: str | Path) -> "Project":
        folder = Path(folder)
        d = json.loads((folder / "project.json").read_text(encoding="utf-8"))
        p = cls(folder, d.get("name") or folder.name)
        p.points = [Point.from_json(x) for x in d.get("points", [])]
        p.frame = d.get("frame")
        p.current = d.get("current")
        p.ref_map = d.get("ref_map")
        p.sets = [str(x) for x in d.get("sets") or []]
        p.groups = {str(k): dict(v) for k, v in (d.get("groups") or {}).items() if isinstance(v, dict)}
        p.refresh_derived()
        return p

    def save(self) -> None:
        with self.lock:
            self.refresh_derived()
            self._prune_groups()
            self.folder.mkdir(parents=True, exist_ok=True)
            data = {"format": FORMAT, "name": self.name, "units": "mm",
                    "frame": self.frame, "current": self.current, "ref_map": self.ref_map, "sets": self.sets,
                    "groups": self.groups, "points": [p.to_json() for p in self.points]}
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(tmp, self.file)

    # -- undo / redo ---------------------------------------------------------------------------
    def _state(self) -> dict:
        return {"frame": dict(self.frame) if self.frame else None, "current": self.current,
                "groups": json.loads(json.dumps(self.groups)), "points": [p.to_json() for p in self.points]}

    def _set_state(self, st: dict) -> None:
        self.frame = dict(st["frame"]) if st["frame"] else None
        self.current = st["current"]
        self.points = [Point.from_json(x) for x in st["points"]]
        self.groups = json.loads(json.dumps(st.get("groups") or {}))
        self.refresh_derived()

    @contextmanager
    def _edit(self, label: str):
        """An undoable edit of the point list: kept only if it succeeds. Yields a dict
        whose "label" can be set once known."""
        with self.lock:
            entry = {"label": label, "kind": "points", "before": None if self._quiet else self._state()}
            yield entry
            if entry["before"] is not None:
                entry["after"] = self._state()
                self._push(entry)

    def _push(self, entry: dict) -> None:
        """A new edit made where the project is now: a child of the current node."""
        nid = self._next_id
        self._next_id += 1
        self.nodes[nid] = {**entry, "id": nid, "parent": self.at, "time": time.strftime("%H:%M:%S"), "last": None}
        self.nodes[self.at]["last"] = nid
        self.at = nid
        self._prune()

    def _children(self, nid: int) -> list[int]:
        return sorted(k for k, n in self.nodes.items() if n["parent"] == nid)

    def _prune(self) -> None:
        """At most UNDO_LIMIT edits: the oldest branch tips go first, then the oldest
        edits on the way here (they can't be undone any more)."""
        while len(self.nodes) - 1 > UNDO_LIMIT:
            parents = {n["parent"] for n in self.nodes.values()}
            leaves = [k for k in self.nodes if k not in parents and k not in (0, self.at)]
            if leaves:
                gone = min(leaves)
            else:  # one line from the start to here: drop its first edit
                gone = self._children(0)[0]
                for k in self._children(gone):
                    self.nodes[k]["parent"] = 0
                self.nodes[0]["label"] = "as far back as is kept"
            parent = self.nodes[gone]["parent"]
            del self.nodes[gone]
            if self.nodes[parent]["last"] == gone:
                kids = self._children(parent)
                self.nodes[parent]["last"] = kids[-1] if kids else None

    @contextmanager
    def quietly(self):
        """Edits in here are not undo steps of their own (part of a bigger one, or an undo)."""
        with self.lock:
            self._quiet += 1
            try:
                yield
            finally:
                self._quiet -= 1

    def remember_piece_edit(self, label: str, do: tuple, undo: tuple) -> None:
        """A change of the reference pieces as an undo step: ``do`` / ``undo`` are
        (op, arg) for the UI server's piece edit."""
        with self.lock:
            if not self._quiet:
                self._push({"label": label, "kind": "pieces", "do": do, "undo": undo})

    def undo_label(self) -> str | None:
        with self.lock:
            return self.nodes[self.at]["label"] if self.at else None

    def redo_label(self) -> str | None:
        with self.lock:
            nxt = self.nodes[self.at]["last"]
            return self.nodes[nxt]["label"] if nxt in self.nodes else None

    def undo(self, run_piece_edit=None) -> str | None:
        """Undo the last edit; returns its label (None: nothing to undo).
        ``run_piece_edit(op, arg)`` makes a reference piece change (the UI server's)."""
        with self.lock:
            if not self.at:
                return None
            node = self.nodes[self.at]
            self._apply(node, "undo", run_piece_edit)
            self.at = node["parent"]
            self.nodes[self.at]["last"] = node["id"]  # Redo comes back this way
            return node["label"]

    def redo(self, run_piece_edit=None) -> str | None:
        """Redo the edit last undone from here (the branch last on)."""
        with self.lock:
            nxt = self.nodes[self.at]["last"]
            if nxt not in self.nodes:
                return None
            node = self.nodes[nxt]
            self._apply(node, "do", run_piece_edit)
            self.at = nxt
            return node["label"]

    def jump(self, to: int, run_piece_edit=None) -> list[str]:
        """Go to any edit in the tree (0: as opened): undo back to where the branches
        meet, then redo down to it. Returns what was undone / redone; stops where a
        step fails (that step's error raised)."""
        with self.lock:
            if to not in self.nodes:
                raise ValueError("that edit is gone (only the latest edits are kept)")
            up = []
            k = self.at
            while k is not None:
                up.append(k)
                k = self.nodes[k]["parent"]
            down = []
            k = to
            while k not in up:
                down.append(k)
                k = self.nodes[k]["parent"]
            meet = k
            done = []
            while self.at != meet:
                done.append("undo " + self.undo(run_piece_edit))
            for k in reversed(down):
                self.nodes[self.at]["last"] = k
                done.append("redo " + self.redo(run_piece_edit))
            return done

    def history_tree(self) -> dict:
        """For the History window: every edit kept (id, parent, label, kind, time) and
        where the project is now."""
        with self.lock:
            return {"at": self.at, "nodes": [{k: n[k] for k in ("id", "parent", "label", "kind", "time")}
                                             for n in sorted(self.nodes.values(), key=lambda n: n["id"])]}

    def _apply(self, node: dict, which: str, run_piece_edit) -> None:
        """Make an edit again ("do") or take it back ("undo")."""
        if node["kind"] == "points":
            self._set_state(node["before" if which == "undo" else "after"])
            self.save()
            return
        if run_piece_edit is None:
            raise ValueError("a reference piece change: undo it in the UI")
        with self.quietly():
            run_piece_edit(*node[which])

    # -- the point list -------------------------------------------------------------------------
    def point(self, name: str) -> Point:
        for p in self.points:
            if p.name == name:
                return p
        raise KeyError(f"no point {name}")

    def new_name(self) -> str:
        """The first free P1, P2, ..."""
        have = {p.name for p in self.points}
        n = 1
        while f"P{n}" in have:
            n += 1
        return f"P{n}"

    def add_point(self, name: str | None = None, group: str = "", nominal: list[float] | None = None) -> Point:
        """A point to capture; without a name it is called P1, P2, ... (rename it later)."""
        with self._edit("add a point") as e:
            name = (name or "").strip() or self.new_name()
            e["label"] = f"add {name}"
            if any(p.name == name for p in self.points):
                raise ValueError(f"there is a point {name} already")
            p = Point(name, group.strip(), nominal)
            self.points.append(p)
            if self.current is None:
                self.current = name
            self.save()
            return p

    def remove_point(self, name: str) -> None:
        self.remove_points([name])

    def remove_points(self, names: list[str]) -> None:
        """Remove points (all or none: a point of the 3-point frame stops it)."""
        with self._edit("remove " + ", ".join(names[:4]) + (", ..." if len(names) > 4 else "")):
            gone = [self.point(n) for n in names]
            for n in names:
                if self.frame and n in self.frame.values():
                    raise ValueError(f"{n} defines the 3-point frame: change the frame first")
            for p in gone:
                self.points.remove(p)
            if self.current in names:
                self.current = self.next_point()
            self.save()

    def set_coordinate(self, name: str, axis: str, value: float) -> None:
        """Type one coordinate of a point (in the project's frame, mm): a new capture
        marked as typed, the other two kept (0 if the point had none)."""
        if axis not in ("x", "y", "z"):
            raise ValueError("axis must be x, y or z")
        value = float(value)
        if not np.isfinite(value):
            raise ValueError("not a number")
        with self._edit(f"set {name} {axis}"):
            p = self.point(name)
            if p.derived is not None:
                raise ValueError(f"{name} is derived ({p.derived['kind']} of {', '.join(p.derived['from'])}): "
                                 "it follows those points")
            tf = self.transform()  # typing in a 3-point frame needs its points captured
            q = np.zeros(3) if p.xyz is None else (p.xyz if tf is None else tf[0] @ (p.xyz - tf[1]))
            q["xyz".index(axis)] = value
            ref = q if tf is None else tf[0].T @ q + tf[1]
            p.captures.append(Capture([round(float(v), 4) for v in ref], 0.0, 0, time.strftime("%Y-%m-%d %H:%M:%S"),
                                      tip="manual", session="typed", frame=self.base_frame() or "reference"))
            self.save()

    def rename_point(self, name: str, new: str) -> None:
        new = new.strip()
        with self._edit(f"rename {name} to {new}"):
            if not new or any(p.name == new for p in self.points):
                raise ValueError(f"'{new}' is empty or taken")
            self.point(name).name = new
            for q in self.points:  # derived points made from it
                if q.derived is not None:
                    q.derived["from"] = [new if n == name else n for n in q.derived["from"]]
                    if q.derived.get("bounds"):
                        q.derived["bounds"] = [new if n == name else n for n in q.derived["bounds"]]
            for g in self.groups.values():  # its tangent size in a line
                t = g.get("tangents") or {}
                if name in t:
                    t[new] = t.pop(name)
            if self.frame:
                self.frame = {k: (new if v == name else v) for k, v in self.frame.items()}
            if self.current == name:
                self.current = new
            self.save()

    # -- derived points ------------------------------------------------------------------------
    def _free(self, prefix: str, taken_groups: bool = False) -> str:
        names = {q.name for q in self.points} | ({q.group for q in self.points} if taken_groups else set())
        return next(f"{prefix} {i}" for i in range(1, len(names) + 2)
                    if f"{prefix} {i}" not in names and not any(n.startswith(f"{prefix} {i} ") for n in names))

    def derive(self, tool: str, names: list[str], name: str | None = None, keep: bool = True) -> list[str]:
        """New derived points (DERIVE_TOOLS) from these points, after the last of them in
        the list; they follow them. An axis is a direct line group of its points.
        ``keep`` False: the points used are taken out of the list and the new points stay
        where they are (their positions are kept inside them). Returns the new names."""
        from .fits import AXIS_EXTEND_MM, AXIS_LENGTH_MM

        names = list(dict.fromkeys(names))
        if tool not in DERIVE_TOOLS:
            raise ValueError(f"derive: one of {', '.join(DERIVE_TOOLS)}")
        pts = [self.point(n) for n in names]
        name = (name or "").strip() or None
        group = None
        if tool == "projection":  # one plane point, the points to put on it
            planes = [q for q in pts if q.derived is not None and q.derived["kind"] == "plane"]
            if len(planes) != 1 or len(pts) < 2:
                raise ValueError("a projection: select one plane point and the points to put on it")
            plane = planes[0]
            used = [q.name for q in pts if q is not plane]
            specs = [(name if name and len(used) == 1 else f"{n} on {plane.name}",
                      {"kind": "projection", "from": [n, plane.name]}) for n in used]
        else:
            need = DERIVE_TOOLS[tool]
            if tool == "intersection" and len(names) != 4:
                raise ValueError("an intersection needs four points: the first two in the list are one line, the last two the other")
            if len(names) < need:
                raise ValueError(f"a {tool} needs {need} points or more (select them first)")
            used = names
            if tool in ("circle axis", "axis"):
                group = name or self._free("axis", taken_groups=True)
                if any(q.group == group for q in self.points):
                    raise ValueError(f"'{group}' is another group's name")
                if tool == "circle axis":
                    specs = [(f"{group} centre", {"kind": "circle", "from": names}),
                             (f"{group} end", {"kind": "circle axis", "from": names, "length_mm": AXIS_LENGTH_MM})]
                else:
                    specs = [(f"{group} a", {"kind": "axis end", "from": names, "end": 0, "extend_mm": AXIS_EXTEND_MM}),
                             (f"{group} mid", {"kind": "midpoint", "from": names}),
                             (f"{group} b", {"kind": "axis end", "from": names, "end": 1, "extend_mm": AXIS_EXTEND_MM})]
            else:
                prefix = {"midpoint": "mid", "circle": "circle", "sphere": "sphere", "plane": "plane",
                          "intersection": "cross"}[tool]
                specs = [(name or self._free(prefix), {"kind": tool, "from": names})]
        for n, _ in specs:
            if any(q.name == n for q in self.points):
                raise ValueError(f"'{n}' is taken")
        if not keep:  # the points used go: nothing else may need them
            if self.frame and set(used) & set(self.frame.values()):
                raise ValueError(f"{', '.join(sorted(set(used) & set(self.frame.values())))} define the 3-point frame: "
                                 "keep the points used")
            for q in self.points:
                if q.name not in used and q.derived is not None and "at" not in q.derived:
                    hit = [n for n in q.derived["from"] if n in used]
                    if hit:
                        raise ValueError(f"{q.name} is made from {', '.join(hit)}: keep the points used")
        label = f"{tool} of {', '.join(names[:4])}{', ...' if len(names) > 4 else ''}" + ("" if keep else " (points not kept)")
        with self._edit(label):
            last = max(self.points.index(q) for q in pts)
            made = [Point(n, group if group is not None else self.points[last].group, derived=d) for n, d in specs]
            self.points[last + 1:last + 1] = made
            self.refresh_derived()
            bad = next((q for q in made if q.xyz is None), None)
            if bad is not None:  # not kept
                for q in made:
                    self.points.remove(q)
                self.refresh_derived()
                raise ValueError(f"no {tool} from {', '.join(names)}: {bad._dinfo.get('error', '')}")
            if group is not None:
                self.groups[group] = {"line": "direct", "tangents": {}}
                self._tidy()
            if not keep:
                where = {n: [round(float(v), 4) for v in self.point(n).xyz] for n in used}
                for q in made:
                    info = {k: v for k, v in q._dinfo.items() if k != "error"}
                    q.derived.update({"at": [round(float(v), 4) for v in q.xyz], "info": info,
                                      "used": {n: where[n] for n in q.derived["from"] if n in where}})
                self.points = [q for q in self.points if q.name not in set(used)]
                if self.current in used:
                    self.current = None
            self.save()
        return [n for n, _ in specs]

    def refresh_derived(self) -> None:
        """Where each derived point is now, from its points (derived from derived too)."""
        from .fits import derive

        by = {p.name: p for p in self.points}
        done: set[str] = set()

        def solve(p: Point, seen: tuple) -> None:
            if p.name in done:
                return
            done.add(p.name)
            p._dxyz, p._dinfo = None, {}
            if "at" in p.derived:  # its points not kept: it stays where it was made
                p._dxyz = np.asarray(p.derived["at"], float)
                p._dinfo = {**(p.derived.get("info") or {}), "fixed": True}
                return
            def where(n: str) -> np.ndarray:
                q = by.get(n)
                if q is None:
                    raise ValueError(f"{n} is gone")
                if q.derived is not None:
                    if n in seen:
                        raise ValueError("it is made from itself")
                    solve(q, seen + (n,))
                if q.xyz is None:
                    raise ValueError(f"{n} isn't captured yet")
                return q.xyz

            try:
                pts = [where(n) for n in p.derived["from"]]
                how = dict(p.derived)
                if p.derived["kind"] == "projection":  # onto the plane of its second point
                    pl = by[p.derived["from"][1]]
                    if pl.derived is None or pl.derived["kind"] != "plane" or "normal" not in pl._dinfo:
                        raise ValueError(f"{pl.name} isn't a plane")
                    how["normal"] = pl._dinfo["normal"]
                    how["corners"] = pl._dinfo.get("corners")
                box_error = None
                if p.derived["kind"] == "plane" and p.derived.get("bounds"):  # its box: optional
                    try:
                        how["bound_pts"] = np.array([where(n) for n in p.derived["bounds"]])
                    except ValueError as e:
                        box_error = f"no box: {e}"
                try:
                    p._dxyz, p._dinfo = derive(p.derived["kind"], np.array(pts), how)
                except ValueError as e:
                    if "bound_pts" not in how or "box" not in str(e):
                        raise
                    how.pop("bound_pts")
                    box_error = f"no box: {e}"
                    p._dxyz, p._dinfo = derive(p.derived["kind"], np.array(pts), how)
                if box_error:
                    p._dinfo["box_error"] = box_error
            except ValueError as e:
                p._dinfo = {"error": str(e)}

        for p in self.points:
            if p.derived is not None:
                solve(p, (p.name,))

    def set_plane_box(self, name: str, names: list[str] | None) -> None:
        """A flat plane's bounding box: the smallest rectangle in the plane around these
        points (its own: its "from" points), or none (None / []). It follows those points;
        a plane made without its points gets its box now, from where they were."""
        from .fits import box_info

        pl = self.point(name)
        if pl.derived is None or pl.derived["kind"] != "plane":
            raise ValueError(f"{name} isn't a plane")
        names = list(dict.fromkeys(names or []))
        with self._edit(f"{name}: " + (f"box from {', '.join(names[:4])}{', ...' if len(names) > 4 else ''}"
                                       if names else "no box")):
            if not names:
                pl.derived.pop("bounds", None)
                for k in ("corners", "box_mm"):
                    (pl.derived.get("info") or {}).pop(k, None)
            elif "at" in pl.derived:  # fixed: the box now, from where the points are (or were)
                used = pl.derived.get("used") or {}
                pts = []
                for n in names:
                    if n in used:
                        pts.append(np.asarray(used[n], float))
                    else:
                        x = self.point(n).xyz
                        if x is None:
                            raise ValueError(f"{n} isn't captured yet")
                        pts.append(x)
                pl.derived["bounds"] = names
                pl.derived.setdefault("info", {}).update(
                    box_info(np.asarray(pl.derived["at"], float), pl.derived["info"]["normal"], np.array(pts)))
            else:
                for n in names:
                    self.point(n)
                old = pl.derived.get("bounds")
                pl.derived["bounds"] = names
                self.refresh_derived()
                if "box_error" in pl._dinfo:  # refused: as it was
                    err = pl._dinfo["box_error"]
                    if old:
                        pl.derived["bounds"] = old
                    else:
                        pl.derived.pop("bounds")
                    self.refresh_derived()
                    raise ValueError(err)
            self.save()

    # -- groups of points -------------------------------------------------------------------
    def new_group_name(self) -> str:
        taken = {p.group for p in self.points}
        return next(f"group {i}" for i in range(1, len(taken) + 2) if f"group {i}" not in taken)

    def set_group(self, names: list[str], group: str) -> str:
        """Put points in a group ("" takes them out of theirs). The members are listed
        together, where the first of them was. Returns the group's name."""
        group = group.strip()
        if not names:
            raise ValueError("select the points first")
        if all(self.point(n).group == group for n in names):
            return group  # in it already: nothing to do
        names = [n for n in dict.fromkeys(names) if self.point(n).group != group]
        with self._edit(f"group {', '.join(names[:4])}{', ...' if len(names) > 4 else ''} as {group}" if group
                        else f"ungroup {', '.join(names[:4])}{', ...' if len(names) > 4 else ''}"):
            moved = [self.point(n) for n in dict.fromkeys(names)]
            if not moved:
                raise ValueError("select the points first")
            ids = {id(p) for p in moved}
            had = [p for p in self.points if p.group == group and id(p) not in ids] if group else []
            for p in moved:
                p.group = group
            if had:  # added to a group there is already: at its end
                rest = [p for p in self.points if id(p) not in ids]
                at = max(i for i, p in enumerate(rest) if p.group == group) + 1
                self.points = rest[:at] + [p for p in self.points if id(p) in ids] + rest[at:]
            self._tidy()  # a new group: together, where its first point was
            self.save()
        return group

    # -- the order of the list (it is also the order a line group joins its points) -----------
    def _blocks(self) -> list[list[Point]]:
        """The list as blocks: a group's points together (where its first point is), a point
        in no group on its own."""
        blocks: list[list[Point]] = []
        at: dict[str, int] = {}
        for p in self.points:
            if p.group and p.group in at:
                blocks[at[p.group]].append(p)
                continue
            if p.group:
                at[p.group] = len(blocks)
            blocks.append([p])
        return blocks

    def _tidy(self) -> None:
        """Each group's points together in the list."""
        self.points = [p for b in self._blocks() for p in b]

    def _reorder(self, label: str, order: list[Point], groups: dict[int, str] | None = None) -> bool:
        """Put the list in this order (and these points in these groups, by id): undoable,
        nothing kept when nothing changes. Returns whether it changed."""
        groups = groups or {}
        if [id(p) for p in order] == [id(p) for p in self.points] and all(
                p.group == groups.get(id(p), p.group) for p in order):
            return False
        with self._edit(label):
            for p in order:
                p.group = groups.get(id(p), p.group)
            self.points = list(order)
            self._tidy()
            self.save()
        return True

    def move_rows(self, names: list[str], to: str | None = None, after: bool = False, group: str | None = None) -> bool:
        """Dragged rows: these points (in list order) put before point `to` (after it:
        ``after``; ``to`` None: at the end of `group`, or of the list) and in its group, or
        in `group` when given ("" none: joining a point in a group puts them in it, a
        point in no group takes them out of theirs)."""
        moving = [p for p in self.points if p.name in set(names)]
        if not moving or len(moving) < len(set(names)):
            missing = sorted(set(names) - {p.name for p in moving})
            raise ValueError(f"no point {missing[0]}" if missing else "select the points first")
        if to is not None and to in names:
            return False  # dropped on itself
        target = self.point(to) if to is not None else None
        g = (target.group if target is not None else "") if group is None else group.strip()
        if target is not None and target.group != g:
            raise ValueError(f"{to} isn't in {g or 'no group'}")
        ids = {id(p) for p in moving}
        rest = [p for p in self.points if id(p) not in ids]
        if target is not None:
            at = next(i for i, p in enumerate(rest) if p is target) + (1 if after else 0)
        elif g and any(p.group == g for p in rest):
            at = max(i for i, p in enumerate(rest) if p.group == g) + 1
        else:
            at = len(rest)
        what = ", ".join(p.name for p in moving[:4]) + (", ..." if len(moving) > 4 else "")
        return self._reorder(f"move {what}" + (f" into {g}" if g and any(p.group != g for p in moving) else ""),
                             rest[:at] + moving + rest[at:], {id(p): g for p in moving})

    def move_group(self, group: str, to: str | None = None, after: bool = False, to_group: str | None = None) -> bool:
        """A dragged group: all its points put before (after) the block of point `to` or of
        group `to_group` (neither: at the end of the list)."""
        blocks = self._blocks()
        mine = next((b for b in blocks if b[0].group == group and group), None)
        if mine is None:
            raise ValueError(f"no group '{group}'")
        others = [b for b in blocks if b is not mine]
        if to is not None or to_group:
            t = self.point(to) if to is not None else None
            key = t.group if t is not None else to_group
            if key == group:
                return False  # dropped on itself
            i = next((i for i, b in enumerate(others) if (b[0].group == key if key else b[0] is t)), None)
            if i is None:
                raise ValueError(f"no group '{to_group}'")
            at = i + (1 if after else 0)
        else:
            at = len(others)
        order = others[:at] + [mine] + others[at:]
        return self._reorder(f"move group {group}", [p for b in order for p in b])

    def nudge(self, names: list[str] = (), groups: list[str] = (), step: int = -1) -> bool:
        """Up / down one place (step -1 / +1): these points within their group (a point in
        no group passes a whole group), these groups past the point or group next to them."""
        if step not in (-1, 1):
            raise ValueError("step: -1 (up) or +1 (down)")
        names, groups = set(names), {g for g in groups if g}
        for n in names:
            self.point(n)  # raises if there's no such point

        def shift(seq: list, chosen) -> list:
            seq = list(seq)
            order = range(len(seq)) if step < 0 else range(len(seq) - 1, -1, -1)
            for i in order:
                j = i + step
                if chosen(seq[i]) and 0 <= j < len(seq) and not chosen(seq[j]):
                    seq[i], seq[j] = seq[j], seq[i]
            return seq

        blocks = [shift(b, lambda p: p.name in names) if b[0].group else b for b in self._blocks()]
        blocks = shift(blocks, lambda b: (b[0].group in groups) if b[0].group else (b[0].name in names))
        what = ", ".join(sorted(groups) + sorted(names))
        return self._reorder(f"move {what} {'up' if step < 0 else 'down'}", [p for b in blocks for p in b])

    def rename_group(self, group: str, new: str) -> None:
        new = new.strip()
        with self._edit(f"rename group {group} to {new}"):
            members = [p for p in self.points if p.group == group]
            if not group or not members:
                raise ValueError(f"no group '{group}'")
            if not new or (new != group and any(p.group == new for p in self.points)):
                raise ValueError(f"'{new}' is empty or another group's name")
            for p in members:
                p.group = new
            if group in self.groups and new != group:
                self.groups[new] = self.groups.pop(group)
            self.save()

    # -- lines: groups whose points are joined in order (spt.lines) ----------------------------
    def _prune_groups(self) -> None:
        """Forget what groups there no longer are, and tangents of points not in them."""
        members: dict[str, set] = {}
        for p in self.points:
            if p.group:
                members.setdefault(p.group, set()).add(p.name)
        for g in list(self.groups):
            if g not in members or self.groups[g].get("line") not in lines.KINDS:
                del self.groups[g]
                continue
            t = self.groups[g].get("tangents") or {}
            self.groups[g]["tangents"] = {n: float(v) for n, v in t.items() if n in members[g]}

    def set_line(self, group: str, kind: str | None) -> None:
        """Make a group a line ("direct" or "spline") or a plain group again (None / "")."""
        if not any(p.group == group for p in self.points) or not group:
            raise ValueError(f"no group '{group}'")
        kind = kind or None
        if kind is not None and kind not in lines.KINDS:
            raise ValueError(f"a line is {' or '.join(lines.KINDS)}")
        if (self.groups.get(group) or {}).get("line") == kind:
            return
        with self._edit(f"{group}: {'a ' + kind + ' line' if kind else 'a plain group'}"):
            if kind is None:
                self.groups.pop(group, None)
            else:
                self.groups.setdefault(group, {"tangents": {}})["line"] = kind
            self.save()

    def set_tangent(self, group: str, name: str, size: float) -> None:
        """A point's tangent size in a spline (1 the usual curve, 0 a corner)."""
        g = self.groups.get(group)
        if g is None or g.get("line") != "spline":
            raise ValueError(f"{group} isn't a spline")
        if self.point(name).group != group:
            raise ValueError(f"{name} isn't in {group}")
        size = float(size)
        if not np.isfinite(size) or not 0 <= size <= lines.TANGENT_MAX:
            raise ValueError(f"a tangent size is 0 to {lines.TANGENT_MAX:g}")
        with self._edit(f"{name}'s tangent in {group}: {size:g}"):
            g.setdefault("tangents", {})[name] = size
            self.save()

    def _line_points(self, group: str, override: dict | None = None) -> tuple[list[str], np.ndarray, list[float], list[str]]:
        """A line's points in order with where they are (the measured frame; ``override``:
        name -> xyz, e.g. while grabbed), their tangent sizes, and the ones not there yet."""
        tan = (self.groups.get(group) or {}).get("tangents") or {}
        names, xyz, sizes, missing = [], [], [], []
        for p in self.points:
            if p.group != group:
                continue
            at = (override or {}).get(p.name, p.xyz)
            if at is None:
                missing.append(p.name)
                continue
            names.append(p.name)
            xyz.append(np.asarray(at, float))
            sizes.append(float(tan.get(p.name, 1.0)))
        return names, np.array(xyz).reshape(-1, 3), sizes, missing

    def line_info(self) -> dict[str, dict]:
        """For the page: each line group's kind, tangent sizes, length (mm) and the points
        it leaves out (not captured)."""
        with self.lock:
            out = {}
            for g, d in self.groups.items():
                kind = d.get("line")
                if kind not in lines.KINDS:
                    continue
                names, xyz, sizes, missing = self._line_points(g)
                out[g] = {"line": kind, "tangents": {n: float(v) for n, v in (d.get("tangents") or {}).items()},
                          "length_mm": round(lines.length(lines.curve(kind, xyz, sizes)), 3) if len(xyz) > 1 else None,
                          "missing": missing}
            return out

    def overlay_lines(self, override: dict | None = None) -> list[tuple[str, np.ndarray]]:
        """The lines to draw: (group, polyline in the measured frame), two points or more."""
        with self.lock:
            out = []
            for g, d in self.groups.items():
                if d.get("line") not in lines.KINDS:
                    continue
                _, xyz, sizes, _ = self._line_points(g, override)
                if len(xyz) > 1:
                    out.append((g, lines.curve(d["line"], xyz, sizes)))
            for p in self.points:  # flat planes' boxes (a closed outline)
                c = p._dinfo.get("corners") if p.derived is not None and not p.hidden and p.xyz is not None else None
                if c:
                    out.append((p.name, np.array(list(c) + [c[0]], float)))
            return out

    def move_points(self, names: list[str], offset=(0.0, 0.0, 0.0), axis: str = "z", degrees: float = 0.0) -> list[str]:
        """Move points as one piece, in the project's frame (mm): turned `degrees` about
        the `axis` through their centre (right-hand rule), then shifted by `offset`. Each
        moved point gets a new capture (Undo or its older captures bring it back);
        points not captured yet are left out. Returns the names moved."""
        offset = np.asarray(offset, float)
        if offset.shape != (3,) or not np.all(np.isfinite(offset)) or not np.isfinite(float(degrees)):
            raise ValueError("the move needs numbers")
        if axis not in ("x", "y", "z"):
            raise ValueError("turn about x, y or z")
        with self._edit(f"move {', '.join(names[:4])}{', ...' if len(names) > 4 else ''}"):
            pts = self._movable(names)
            tf = self.transform()
            q = np.array([p.xyz if tf is None else tf[0] @ (p.xyz - tf[1]) for p in pts])
            a = np.radians(float(degrees))
            c, s = np.cos(a), np.sin(a)
            i, j = {"x": (1, 2), "y": (2, 0), "z": (0, 1)}[axis]
            turn = np.eye(3)
            turn[i, i], turn[i, j], turn[j, i], turn[j, j] = c, -s, s, c
            centre = q.mean(axis=0)
            q = (q - centre) @ turn.T + centre + offset

            def fn(x):  # the move, in the measured frame (for what moves with a point: a plane's box)
                y = np.asarray(x, float) if tf is None else tf[0] @ (np.asarray(x, float) - tf[1])
                y = (y - centre) @ turn.T + centre + offset
                return y if tf is None else tf[0].T @ y + tf[1]

            self._moved(pts, [new if tf is None else tf[0].T @ new + tf[1] for new in q], fn)
        return [p.name for p in pts]

    def transform_points(self, names: list[str], R: np.ndarray, t: np.ndarray, label: str = "move") -> list[str]:
        """Move points as one piece in the frame they are measured in (the reference,
        or the camera): X -> R X + t (e.g. following the wand). Like move_points: new
        captures, points not captured left out. Returns the names moved."""
        R, t = np.asarray(R, float), np.asarray(t, float)
        if R.shape != (3, 3) or t.shape != (3,) or not (np.all(np.isfinite(R)) and np.all(np.isfinite(t))):
            raise ValueError("the move needs numbers")
        with self._edit(f"{label} {', '.join(names[:4])}{', ...' if len(names) > 4 else ''}"):
            pts = self._movable(names)
            self._moved(pts, [R @ p.xyz + t for p in pts], lambda x: R @ np.asarray(x, float) + t)
        return [p.name for p in pts]

    def _movable(self, names: list[str]) -> list[Point]:
        pts = [p for p in (self.point(n) for n in dict.fromkeys(names))
               if p.capture is not None or (p.derived is not None and "at" in p.derived)]
        if not pts:
            raise ValueError("none of these points is captured yet")
        if self.frame:
            held = [p.name for p in pts if p.name in self.frame.values()]
            if held:
                raise ValueError(f"{', '.join(held)} define the 3-point frame: moving them moves the frame; "
                                 "change the frame first")
        return pts

    def _moved(self, pts: list[Point], new_xyz, fn=None) -> None:
        """A new capture per point at its new place (measured frame), marked moved."""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        for p, ref in zip(pts, new_xyz):
            if p.derived is not None:  # made without its points: it is where "at" says
                info = p.derived.setdefault("info", {})
                if fn is not None:  # its directions and box go with it
                    old = np.asarray(p.derived["at"], float)
                    for key in ("normal", "axis"):
                        if key in info:
                            d = fn(old + np.asarray(info[key], float)) - fn(old)
                            info[key] = [round(float(x), 6) for x in d / np.linalg.norm(d)]
                    if "corners" in info:
                        info["corners"] = [[round(float(x), 4) for x in fn(c)] for c in info["corners"]]
                p.derived["at"] = [round(float(v), 4) for v in ref]
                info["moved"] = True
                continue
            p.captures.append(Capture(**{**p.capture.to_json(), "xyz": [round(float(v), 4) for v in ref],
                                         "time": now, "session": "moved", "pending": False}))
        self.save()

    def place(self, spec) -> np.ndarray:
        """A place in the project's frame: {"point": name} (where it is) or {"xyz": [x, y, z]}."""
        if isinstance(spec, dict) and isinstance(spec.get("point"), str):
            row = next((r for r in self.table() if r["name"] == spec["point"]), None)
            if row is None:
                raise ValueError(f"no point {spec['point']}")
            if row["xyz"] is None:
                raise ValueError(f"{spec['point']} isn't captured yet")
            return np.asarray(row["xyz"], float)
        try:
            xyz = np.asarray([float(v) for v in spec["xyz"]], float)
        except (TypeError, ValueError, KeyError):
            raise ValueError("a place: a point, or x, y, z (mm)") from None
        if xyz.shape != (3,) or not np.all(np.isfinite(xyz)):
            raise ValueError("a place: x, y, z (mm)")
        return xyz

    def set_sets(self, names: list[str]) -> None:
        """The board / marker sets in use (the ones included while it is open)."""
        with self.lock:
            if list(names) != self.sets:
                self.sets = list(names)
                self.save()

    def set_hidden(self, name: str | list[str], hidden: bool) -> None:
        """Show or hide points (a name or a list) in the camera views' overlay."""
        with self.lock:
            for n in [name] if isinstance(name, str) else name:
                self.point(n).hidden = bool(hidden)
            self.save()

    def group_info(self, rows: list[dict] | None = None) -> dict[str, dict]:
        """Each group's row in the list: its points' centre (the project's frame; the
        average of those with a place), their average confidence, whether all are hidden,
        and what line it is (line_info). ``rows``: the table, if made already."""
        rows = self.table() if rows is None else rows
        lines_ = self.line_info()
        out = {}
        for g in dict.fromkeys(r["group"] for r in rows if r["group"]):
            mem = [r for r in rows if r["group"] == g]
            have = [r["xyz"] for r in mem if r["xyz"] is not None]
            spreads = [r["spread_mm"] for r in mem if r["spread_mm"] is not None and r["confidence"]
                       and r["confidence"]["level"] in ("high", "medium", "low")]  # measured, not typed
            levels = [r["confidence"]["level"] for r in mem if r["confidence"]]
            conf = None
            if spreads:
                avg = float(np.mean(spreads))
                level = "high" if avg <= 0.5 else "medium" if avg <= 1.5 else "low"
                low = [r["name"] for r in mem if r["confidence"] and r["confidence"]["level"] == "low"]
                conf = {"level": level, "text": f"±{avg:.2f} mm avg",
                        "detail": f"average tip scatter of its {len(spreads)} measured point{'s' if len(spreads) != 1 else ''}"
                                  f" (worst ±{max(spreads):.2f} mm)" + (f"; low: {', '.join(low)}" if low else "")}
            elif levels:
                kind = levels[0] if len(set(levels)) == 1 else "typed"
                conf = {"level": kind, "text": kind if len(set(levels)) == 1 else " / ".join(sorted(set(levels))),
                        "detail": "no measured points: " + ", ".join(sorted(set(levels)))}
            out[g] = {"line": None, "tangents": {}, "length_mm": None, "missing": [], **lines_.get(g, {}),
                      "count": len(mem), "placed": len(have),
                      "xyz": [round(float(v), 3) for v in np.mean(have, axis=0)] if have else None,
                      "confidence": conf, "hidden": all(r["hidden"] for r in mem)}
        return out

    def overlay_points(self) -> list[tuple[str, np.ndarray, bool]]:
        """The captured, visible points for the overlay: (name, reference-frame xyz,
        is the current point)."""
        with self.lock:
            return [(p.name, p.xyz, p.name == self.current) for p in self.points
                    if p.xyz is not None and not p.hidden]

    def reference_map(self) -> str | None:
        """The reference map the project measures from (file name): the one set by
        Digitize, else the latest capture's."""
        with self.lock:
            if self.ref_map:
                return self.ref_map
            caps = [c for p in self.points for c in p.captures if c.ref_map]
        return max(caps, key=lambda c: c.time).ref_map if caps else None

    def set_reference_map(self, name: str | None) -> None:
        with self.lock:
            if self.ref_map != name:
                self.ref_map = name
                self.save()

    def reference_square_mm(self) -> float | None:
        """The reference board square size of the latest capture that recorded one."""
        with self.lock:
            caps = [c for p in self.points for c in p.captures if c.ref_square_mm]
        return max(caps, key=lambda c: c.time).ref_square_mm if caps else None

    def import_csv(self, text: str) -> list[str]:
        """Add the points of a point-list CSV (name[, group][, x, y, z]); existing names
        are skipped. Returns the names added."""
        rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
        if not rows or "name" not in {k.strip().lower() for k in rows[0]}:
            raise ValueError("the CSV needs a header with a 'name' column (and optionally group, x, y, z)")
        added = []
        with self._edit("import points") as e:
            have = {p.name for p in self.points}
            for row in rows:
                row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                name = row.get("name", "")
                if not name or name in have:
                    continue
                nominal = None
                if all(row.get(k) for k in ("x", "y", "z")):
                    try:
                        nominal = [float(row["x"]), float(row["y"]), float(row["z"])]
                    except ValueError:
                        raise ValueError(f"{name}: x, y, z must be numbers") from None
                self.points.append(Point(name, row.get("group", ""), nominal))
                have.add(name)
                added.append(name)
            if self.current is None:
                self.current = self.next_point()
            e["label"] = f"import {len(added)} point(s)"
            self.save()
        return added

    # -- capturing -----------------------------------------------------------------------------
    def next_point(self, after: str | None = None) -> str | None:
        """The next point without a capture (after `after` in list order, wrapping)."""
        names = [p.name for p in self.points]
        if not names:
            return None
        start = names.index(after) + 1 if after in names else 0
        order = names[start:] + names[:start]
        return next((n for n in order if not self.point(n).captures), None)

    def select(self, name: str | None) -> None:
        with self.lock:
            if name is not None:
                self.point(name)
            self.current = name
            self.save()

    def base_frame(self) -> str | None:
        """What this project's captures are measured from (set by its first capture):
        "reference" or "camera: <camera name>"; None before any capture."""
        with self.lock:
            return next((c.frame for p in self.points for c in p.captures if not c.pending), None)

    def record(self, name: str, capture: Capture) -> str | None:
        """Add a capture to `name`; the next point to capture becomes current. Refuses a
        capture measured from something else than the project's other captures."""
        if not np.all(np.isfinite(capture.xyz)):
            raise ValueError("not recorded: the position is not a number (a bad frame)")
        with self._edit(f"capture {name}"):
            base = self.base_frame()
            if base is not None and capture.frame != base and not capture.pending:
                raise ValueError(f"not recorded: this project's points are measured from {describe_base(base)}, "
                                 f"this capture from {describe_base(capture.frame)}; use another project")
            self.point(name).captures.append(capture)
            self.current = self.next_point(after=name)
            self.save()
            return self.current

    def waiting_points(self) -> list[tuple[str, np.ndarray]]:
        """Points whose latest capture waits for the board: (name, camera xyz)."""
        with self.lock:
            return [(p.name, np.asarray(p.waiting.xyz, float)) for p in self.points if p.waiting is not None]

    def join_waiting(self, R: np.ndarray, t: np.ndarray) -> list[str]:
        """Bring the waiting captures into the board's frame with the board's pose now
        (X_cam = R X_board + t), assuming the camera has not moved since they were taken."""
        names = []
        with self._edit("join the waiting points"):
            for p in self.points:
                for c in p.captures:
                    if c.pending:
                        c.xyz = [round(float(v), 4) for v in R.T @ (np.asarray(c.xyz, float) - t)]
                        c.frame, c.pending, c.joined = "reference", False, True
                        names.append(p.name)
            self.save()
        return names

    def reframe(self, R: np.ndarray, t: np.ndarray) -> int:
        """The reference's origin changed (X_new = R X_old + t): every capture measured
        from the reference moves into the new frame (the points stay where they are).
        Captures in camera coordinates (waiting, or a camera-frame project) don't change.
        Returns how many moved."""
        n = 0
        with self._edit("move the points into a new frame"):
            for p in self.points:
                for c in p.captures:
                    if c.frame == "reference" and not c.pending and np.all(np.isfinite(c.xyz)):
                        c.xyz = [round(float(v), 4) for v in R @ np.asarray(c.xyz, float) + t]
                        n += 1
            self.save()
        return n

    def drop_waiting(self) -> list[str]:
        """Throw away the captures waiting for the board."""
        with self._edit("discard the waiting points"):
            names = [p.name for p in self.points if any(c.pending for c in p.captures)]
            for p in self.points:
                p.captures = [c for c in p.captures if not c.pending]
            self.save()
        return names

    def drop_last_capture(self, name: str) -> None:
        with self._edit(f"drop the last capture of {name}"):
            p = self.point(name)
            if p.captures:
                p.captures.pop()
            self.current = name
            self.save()

    # -- the frame -----------------------------------------------------------------------------
    def set_frame(self, origin: str | None, x: str | None = None, xy: str | None = None) -> None:
        """The 3-point frame, or the reference board's (origin None)."""
        with self._edit("change the frame"):
            if origin is None:
                self.frame = None
            else:
                names = [origin, x, xy]
                for n in names:
                    self.point(n)
                if len(set(names)) < 3:
                    raise ValueError("the 3-point frame needs three different points")
                self.frame = {"origin": origin, "x": x, "xy": xy}
            self.save()

    def transform(self) -> tuple[np.ndarray, np.ndarray] | None:
        """(R, o) from the reference frame to the 3-point frame, or None (reference frame).
        Raises ValueError if the frame's points are not captured yet."""
        if not self.frame:
            return None
        pts = []
        for key in ("origin", "x", "xy"):
            p = self.point(self.frame[key])
            if p.xyz is None:
                raise ValueError(f"capture {p.name} (the 3-point frame's {key}) first")
            pts.append(p.xyz)
        return frame_from_points(*pts)

    def frame_text(self) -> str:
        if not self.frame:
            base = self.base_frame()
            return "reference board" if base in (None, "reference") else describe_base(base)
        f = self.frame
        return f"3-point: origin {f['origin']}, +x {f['x']}, x-y plane {f['xy']}"

    def in_frame(self, xyz: np.ndarray) -> np.ndarray:
        """A reference-frame position in the project's frame."""
        tf = self.transform()
        if tf is None:
            return np.asarray(xyz, float)
        R, o = tf
        return R @ (np.asarray(xyz, float) - o)

    # -- results -------------------------------------------------------------------------------
    def table(self, strict: bool = False) -> list[dict]:
        """Every point in the project's frame (for the page and the export). While a
        3-point frame still misses a capture, the reference board's frame is used
        (``strict``: refuse instead)."""
        try:
            tf = self.transform()
        except ValueError:
            if strict:
                raise
            tf = None
        out = []
        for p in self.points:
            used = p.capture
            row = {"name": p.name, "group": p.group, "captures": len([c for c in p.captures if c.usable]),
                   "xyz": None, "spread_mm": None, "nominal": p.nominal, "deviation_mm": None, "hidden": p.hidden,
                   "confidence": None, "waiting_xyz": None}
            if p.waiting is not None:  # camera coordinates until joined
                row["waiting_xyz"] = [round(float(v), 3) for v in p.waiting.xyz]
            if p.derived is not None:
                row["derived"] = {"kind": p.derived["kind"], "from": list(p.derived["from"]),
                                  **{k: v for k, v in p._dinfo.items() if k not in ("axis", "normal", "corners")},
                                  **({"bounds": list(p.derived["bounds"])} if p.derived.get("bounds") else {})}
                info = p._dinfo
                detail = (f"{p.derived['kind']} of {', '.join(p.derived['from'])}"
                          + (" (those points not kept)" if info.get("fixed") else "")
                          + (f": {info['text']}" if info.get("text") else "")
                          + (f", the points {info['rms_mm']:.2f} mm RMS off it" if "rms_mm" in info else "")
                          + (f", {info['length_mm']:.2f} mm apart" if "length_mm" in info else "")
                          + (f", the lines {info['angle_deg']:.1f}\u00b0 apart" if "angle_deg" in info else "")
                          + (", normal ({:.3f}, {:.3f}, {:.3f}) in the measured frame".format(*info["normal"])
                             if "normal" in info else "")
                          + (f"; box {info['box_mm'][0]:.1f} x {info['box_mm'][1]:.1f} mm from "
                             f"{', '.join(p.derived.get('bounds') or [])}" if "box_mm" in info else "")
                          + (f"; {info['box_error']}" if info.get("box_error") else "")
                          + (f"; {info['error']}" if info.get("error") else "")
                          + ("; it stays where it was made" if info.get("fixed") else "; it follows those points"))
                row["confidence"] = {"level": "derived" if p.xyz is not None else "low",
                                     "text": p.derived["kind"] if p.xyz is not None else "can't be made",
                                     "detail": detail}
                if p.xyz is not None:
                    xyz = p.xyz if tf is None else tf[0] @ (p.xyz - tf[1])
                    row["xyz"] = [round(float(v), 3) for v in xyz]
                    if p.nominal is not None:
                        row["deviation_mm"] = [round(float(a - b), 3) for a, b in zip(xyz, p.nominal)]
            elif used is not None:
                xyz = p.xyz if tf is None else tf[0] @ (p.xyz - tf[1])
                row["xyz"] = [round(float(v), 3) for v in xyz]
                row["spread_mm"] = round(used.spread_mm, 3)
                row["confidence"] = confidence(used)
                if p.nominal is not None:
                    row["deviation_mm"] = [round(float(a - b), 3) for a, b in zip(xyz, p.nominal)]
            out.append(row)
        return out

    def export_csv(self, path: str | Path | None = None) -> Path:
        """The points in the project's frame (mm), with nominal and deviation if given."""
        tf = self.transform()  # raises if the 3-point frame's points are missing
        path = Path(path or self.folder / f"{self.name}_points_{time.strftime('%Y%m%d_%H%M%S')}.csv")
        frame = "3-point" if tf is not None else (self.base_frame() or "reference")
        with open(path, "w", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["name", "group", "x", "y", "z", "spread_mm", "captures", "frame",
                         "nominal_x", "nominal_y", "nominal_z", "dev_x", "dev_y", "dev_z"])
            for row in self.table(strict=True):
                xyz = row["xyz"] or ["", "", ""]
                nom = row["nominal"] or ["", "", ""]
                dev = row["deviation_mm"] or ["", "", ""]
                wr.writerow([row["name"], row["group"], *xyz, "" if row["spread_mm"] is None else row["spread_mm"],
                             row["captures"], frame, *nom, *dev])
        return path


def describe_base(base: str) -> str:
    if base == "reference":
        return "the reference board"
    return f"the camera {base.removeprefix('camera:').strip()} (it must not move)"


def list_projects(root: str | Path | None = None) -> list[str]:
    root = Path(root or paths.PROJECTS)
    return sorted(p.parent.name for p in root.glob("*/project.json"))
