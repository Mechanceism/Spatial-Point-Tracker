"""What can be printed, for the UI's Boards window: the files already made (boards,
loose markers, wand templates) to download, and new ones made with chosen sizes.

- **A board** (the reference or the target layout) with another square size or paper.
  It has the **same marker IDs** as the printed board of that layout: use one of them
  at a time, and give its square size in the job's settings (reference square).
- **A new board**: its own grid (columns x rows of squares), square and marker size,
  with IDs (DICT_5X5_250) from the pool after the preset loose markers (to 249).
- **Loose markers** of chosen sizes: IDs from the same pool.

A new board or a sheet of loose markers is a **set**: its PDF and ``<name>.set.json``
(its IDs and sizes, and how it was made) in ``output/print/custom/``. Reference maps and
Digitize know a set's pieces only while it is **included** (``include``): none is when
the program starts, so sets can reuse IDs (the pool is small) as long as two sets with
the same IDs are never included together (refused). A set's file can be kept elsewhere
and imported again (``import_set``); ``renumber`` remakes a set on IDs free now.
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import asdict
from pathlib import Path

import cv2

from . import paths
from .boards import PROBE, REFERENCE, TARGET, BoardSpec
from .markermap import FIRST_LOOSE_ID, MARKER_DICTIONARY_NAME
from .pdf import write_pdf

# Paper, mm (width, height): portrait for marker sheets; boards are printed landscape.
PAPERS = {"letter": (215.9, 279.4), "a4": (210.0, 297.0), "tabloid": (279.4, 431.8), "a3": (297.0, 420.0)}
BOARD_LAYOUTS = {"reference": REFERENCE, "target": TARGET, "probe": PROBE}  # probe: the S23 phone's wand board
PHONE = "phone/"  # downloads from output/probes: the wand board pictures made for a phone's screen
NEW_BOARD = "new"  # make_board's layout for a board of its own grid and IDs
MARKER_RATIO = 0.72  # a new board's marker side / square side (as the printed boards)
SET_SUFFIX = ".set.json"
SET_KIND = "spt-print-set"
RECENT = "recent_sets.json"  # when each set was last made, imported or included
_included: list[str] = []  # the sets in use now (this run of the program only)
DOWNLOAD_SUFFIXES = {".pdf": "application/pdf", ".png": "image/png", ".json": "application/json"}
ABOUT = {
    "print_all_letter.pdf": "the preset prints in one file: both boards and loose markers 100-177 (letter); "
                            "not what is made here",
    "boards/boards_letter.pdf": "the reference board (7 x 5, 30 mm) and the target board (5 x 4, 25 mm)",
    "boards/boards_a4.pdf": "the reference and target boards (A4)",
    "boards/reference_preview.png": "picture of the reference board",
    "boards/target_preview.png": "picture of the target board",
    "markers/loose_markers.pdf": "the loose markers, 165 to 25 mm (IDs 100 on)",
    "markers/loose_markers.json": "the preset loose markers' sizes by ID (what maps use)",
    "markers/preview.png": "picture of a loose marker sheet",
    "templates/hex30_template.pdf": "hex30 wand: folding template",
    "templates/hex60_template.pdf": "hex60 wand: folding template",
}


def print_root() -> Path:
    return Path(paths.PRINT)


def custom_dir() -> Path:
    return print_root() / "custom"


def list_prints() -> list[dict]:
    """The files under output/print that can be downloaded: path (relative, with /),
    group (its folder), size (bytes), what it is."""
    root = print_root()
    if not root.is_dir():
        return []
    out = []
    for p in sorted(Path(paths.PROBES).glob("*.png")) if Path(paths.PROBES).is_dir() else []:
        out.append({"path": PHONE + p.name, "name": p.name, "group": "phone", "bytes": p.stat().st_size,
                    "about": "the wand board for a phone's screen, at its pixels: show it full screen on the phone "
                             "(made by probe-image; its size is in the .probe.json beside it)"})
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in DOWNLOAD_SUFFIXES:
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith("custom/") and p.name == RECENT:
            continue
        meta = _custom_about(p) if rel.startswith("custom/") else None
        group = rel.split("/")[0] if "/" in rel else "all"
        item = {"path": rel, "name": p.name, "group": group, "bytes": p.stat().st_size, "about": meta or ABOUT.get(rel, "")}
        if p.name.endswith(SET_SUFFIX):
            item["set"] = p.name[:-len(SET_SUFFIX)]
            item["about"] = "the set's file: its IDs and sizes (keep it; File, Import set brings it back)"
        elif rel.startswith("custom/") and (p.parent / (p.stem + SET_SUFFIX)).exists():
            item["set"] = p.stem
        out.append(item)
    return out


def download_path(rel: str) -> Path:
    """The file a download asks for: only a listed file under output/print."""
    root = print_root().resolve()
    if rel.startswith(PHONE):  # a phone-screen wand board picture
        root, rel = Path(paths.PROBES).resolve(), rel[len(PHONE):]
        if not rel.lower().endswith(".png"):
            raise FileNotFoundError(rel)
    p = (root / rel).resolve()
    if not p.is_relative_to(root) or not p.is_file() or p.suffix.lower() not in DOWNLOAD_SUFFIXES:
        raise FileNotFoundError(rel)
    return p


def _custom_about(p: Path) -> str:
    side = p.with_suffix(".about.txt")
    return side.read_text(encoding="utf-8").strip() if side.exists() else ""


def _slug(x: float) -> str:
    return re.sub(r"\.?0+$", "", f"{x:.2f}").replace(".", "p")


# -- boards --------------------------------------------------------------------------------------
def board_fits(width_mm: float, height_mm: float, paper: str) -> bool:
    """A board page (landscape): the title above, the scale bars below and to the right."""
    from .printable import LEFT_MM, TOP_MM

    pw, ph = sorted(PAPERS[paper], reverse=True)
    return LEFT_MM + width_mm + 12.0 + 22.0 <= pw and TOP_MM + height_mm + 8.0 + 8.0 <= ph


def _fit_hint(spec: BoardSpec, paper: str) -> str:
    """What does fit on that paper: the largest square for this grid; with this square,
    the most columns (at these rows) and the most rows (at these columns)."""
    cx, cy, s = spec.squares_x, spec.squares_y, spec.square_mm
    sq = max((x / 2 for x in range(10, 401) if board_fits(cx * x / 2, cy * x / 2, paper)), default=0.0)
    out = f"{cx} x {cy} fits with squares up to {sq:g} mm" if sq else f"{cx} x {cy} doesn't fit at any size"
    cols = max((c for c in range(3, 41) if board_fits(c * s, cy * s, paper)), default=0)
    rows = max((r for r in range(3, 41) if board_fits(cx * s, r * s, paper)), default=0)
    more = [f"{cols} columns (at {cy} rows)" if cols else "", f"{rows} rows (at {cx} columns)" if rows else ""]
    more = [m for m in more if m]
    if more:
        out += f"; with {s:g} mm squares: up to " + " or ".join(more)
    return out + "; or larger paper"


def make_board(layout: str, square_mm: float, paper: str = "letter", columns: int | None = None,
               rows: int | None = None, marker_mm: float | None = None) -> tuple[Path, list[str]]:
    """A board to print. ``layout`` reference / target / probe (the S23 phone's wand
    board, 4 x 8, IDs 40-55): that board with another square
    size (its grid, IDs and marker-in-square as printed). ``new``: a board of its own,
    ``columns`` x ``rows`` squares, marker ``marker_mm`` (default 72 % of the square),
    new IDs, recorded so maps and Digitize know it. Refused if it doesn't fit the paper.
    Returns the PDF and what to know about it."""
    from .markersheet import MAX_ID
    from .printable import board_page

    if layout not in BOARD_LAYOUTS and layout != NEW_BOARD:
        raise ValueError(f"layout: one of {', '.join(BOARD_LAYOUTS)}, {NEW_BOARD}")
    if paper not in PAPERS:
        raise ValueError(f"paper: one of {', '.join(PAPERS)}")
    try:
        square_mm = float(square_mm)
    except (TypeError, ValueError):
        raise ValueError("square size: a number (mm)") from None
    if not math.isfinite(square_mm) or not 5.0 <= square_mm <= 200.0:
        raise ValueError("square size: 5 to 200 mm")
    if layout == NEW_BOARD:
        try:
            columns, rows = int(columns), int(rows)
        except (TypeError, ValueError):
            raise ValueError("a new board: give columns and rows (squares across and down)") from None
        if not (3 <= columns <= 40 and 3 <= rows <= 40):
            raise ValueError("columns and rows: 3 to 40 squares each")
        marker_mm = square_mm * MARKER_RATIO if marker_mm in (None, "", 0) else float(marker_mm)
        if not math.isfinite(marker_mm) or not 0.5 * square_mm <= marker_mm <= 0.85 * square_mm:
            raise ValueError(f"marker size: half to 85 % of the square ({0.5 * square_mm:g} to "
                             f"{0.85 * square_mm:g} mm), so each marker keeps a white border in its square")
        count = len(BoardSpec("n", columns, rows, square_mm, marker_mm, 0).ids)
        first = free_start(count)
        if first is None:
            raise ValueError(f"not enough marker IDs left: a {columns} x {rows} board has {count} markers, "
                             f"{_free_text()}")
        spec = BoardSpec(f"board{first}", columns, rows, square_mm, round(marker_mm, 3), first,
                         dictionary=cv2.aruco.DICT_5X5_250)
    else:
        spec = BOARD_LAYOUTS[layout].scaled(square_mm)
    w, h = spec.size_mm
    if not board_fits(w, h, paper):
        raise ValueError(f"too big for {paper} paper: {spec.squares_x} x {spec.squares_y} squares of {square_mm:g} mm "
                         f"is {w:g} x {h:g} mm (with its scale bars it needs more); {_fit_hint(spec, paper)}")
    ids = spec.ids
    out = custom_dir() / (_unused_stem(f"{spec.name}_{spec.squares_x}x{spec.squares_y}_{_slug(square_mm)}mm_{paper}")
                          + ".pdf" if layout == NEW_BOARD else f"{layout}_{_slug(square_mm)}mm_{paper}.pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    write_pdf(out, [board_page(spec, paper)])
    what = f"new board {spec.name}" if layout == NEW_BOARD else f"{layout} board"
    about = (f"{what}, {spec.squares_x} x {spec.squares_y} squares of {square_mm:g} mm, markers {spec.marker_mm:g} mm "
             f"({w:g} x {h:g} mm), IDs {ids[0]}-{ids[-1]}, {paper}")
    out.with_suffix(".about.txt").write_text(about, encoding="utf-8")
    check = (f"measure the print: {spec.squares_x - 2} squares across = {(spec.squares_x - 2) * square_mm:g} mm")
    if layout == NEW_BOARD:
        _write_set(out, about, paper, boards=[spec],
                   make={"type": "board", "columns": columns, "rows": rows, "square_mm": square_mm,
                         "marker_mm": spec.marker_mm})
        return out, [f"wrote {out}: {about}",
                     f"a set ({out.stem}{SET_SUFFIX}, download it to keep it), included now: Digitize learns the "
                     f"{spec.name} board as a reference piece like the printed ones; {check}"]
    lines = [f"wrote {out}: {about}",
             f"same marker IDs as the printed {layout} board: use one of them at a time, and give "
             f"{square_mm:g} mm as the reference square in the job's settings ({check})"]
    if layout == "reference":
        lines.append("reference maps assume the printed 30 mm board: map again with this one, or keep it apart")
    return out, lines


# -- sets: boards and markers made here -------------------------------------------------------
def _set_path(name: str) -> Path:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ValueError(f"no set '{name}'")
    return custom_dir() / (name + SET_SUFFIX)


def has_set(name: str) -> bool:
    try:
        return _set_path(name).is_file()
    except ValueError:
        return False


def load_set(name: str) -> dict:
    path = _set_path(name)
    if not path.is_file():
        raise ValueError(f"no set '{name}'")
    return check_set(json.loads(path.read_text(encoding="utf-8")))


def check_set(d) -> dict:
    """A set's JSON, checked: sizes by ID, boards, all on DICT_5X5_250 IDs of the pool."""
    from .markersheet import MAX_ID

    if not isinstance(d, dict) or d.get("kind") != SET_KIND:
        raise ValueError("not a board / marker set file (made in the Boards window: <name>.set.json)")
    if d.get("dictionary", MARKER_DICTIONARY_NAME) != MARKER_DICTIONARY_NAME:
        raise ValueError(f"the set is for {d.get('dictionary')}, not {MARKER_DICTIONARY_NAME}")
    try:
        sizes = {int(k): float(v) for k, v in (d.get("sizes_mm") or {}).items()}
        boards = [BoardSpec(**b) for b in d.get("boards") or []]
    except (TypeError, ValueError, AttributeError) as e:
        raise ValueError(f"the set's IDs or boards can't be read: {e}") from None
    ids = list(sizes) + [i for b in boards for i in b.ids]
    if not ids:
        raise ValueError("the set has no markers")
    low = first_set_id()
    if len(set(ids)) != len(ids) or min(ids) < low or max(ids) > MAX_ID:
        raise ValueError(f"the set's IDs must be different and {low}-{MAX_ID} (the preset prints use the others)")
    if not all(math.isfinite(v) and 5.0 <= v <= 400.0 for v in sizes.values()):
        raise ValueError("the set's marker sizes: 5 to 400 mm")
    return {**d, "sizes_mm": {str(k): v for k, v in sorted(sizes.items())}, "boards": [asdict(b) for b in boards]}


def set_ids(d: dict) -> list[int]:
    return sorted([int(k) for k in d.get("sizes_mm") or {}] + [i for b in d.get("boards") or [] for i in BoardSpec(**b).ids])


def _id_text(ids) -> str:
    """180-183, 190"""
    ids, runs = sorted(ids), []
    for i in ids:
        if runs and i == runs[-1][1] + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return ", ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in runs)


def _recent() -> dict[str, float]:
    path = custom_dir() / RECENT
    try:
        return {str(k): float(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def _touch(name: str) -> None:
    rec = _recent()
    rec[name] = time.time()
    custom_dir().mkdir(parents=True, exist_ok=True)
    (custom_dir() / RECENT).write_text(json.dumps(rec, indent=1), encoding="utf-8")


def list_sets() -> list[dict]:
    """Every set in output/print/custom: the included first, then the most recently used."""
    root = custom_dir()
    rec = _recent()
    out = []
    for path in sorted(root.glob("*" + SET_SUFFIX)) if root.is_dir() else []:
        name = path.name[:-len(SET_SUFFIX)]
        try:
            d = check_set(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            out.append({"name": name, "error": str(e), "included": False, "used": 0.0})
            continue
        pdf = path.with_name(name + ".pdf")
        out.append({"name": name, "about": d.get("about", ""), "ids": _id_text(set_ids(d)), "count": len(set_ids(d)),
                    "included": name in _included, "used": rec.get(name, path.stat().st_mtime),
                    "json": f"custom/{path.name}", "pdf": f"custom/{pdf.name}" if pdf.exists() else None,
                    "renumber": bool(d.get("make"))})
    return sorted(out, key=lambda x: (not x["included"], -x["used"], x["name"]))


def included_sets() -> list[str]:
    return [n for n in _included if _set_path(n).is_file()]


def _clashes(ids, but: str | None = None) -> dict[str, list[int]]:
    """Included sets (other than `but`) holding any of these IDs: name -> the IDs."""
    ids, out = set(ids), {}
    for n in included_sets():
        if n != but:
            both = sorted(ids & set(set_ids(load_set(n))))
            if both:
                out[n] = both
    return out


def include(name: str) -> list[str]:
    """Use a set's pieces (maps, Digitize): refused if an included set has its IDs."""
    d = load_set(name)
    if name in _included:
        return [f"set {name} is included already"]
    clash = _clashes(set_ids(d))
    if clash:
        raise ValueError(f"set {name} can't be included: marker IDs " + "; ".join(
            f"{_id_text(v)} are in set {k}" for k, v in clash.items()) +
            " (included). Two prints with the same IDs can't be told apart: leave that set out first, "
            "or renumber this one (a new print)")
    _included.append(name)
    _touch(name)
    return [f"set {name} included: IDs {_id_text(set_ids(d))}"]


def leave_out(name: str) -> list[str]:
    if name not in _included:
        return [f"set {name} isn't included"]
    _included.remove(name)
    return [f"set {name} left out: its IDs are free for other sets"]


def use_sets(names: list[str]) -> list[str]:
    """Exactly these sets included (a project opened: its sets), the others left out.
    A set missing, or clashing with one before it, stays out and is said."""
    lines = []
    for n in [x for x in included_sets() if x not in names]:
        lines += leave_out(n)
    for n in names:
        if n in _included:
            continue
        try:
            lines += include(n)
        except ValueError as e:
            lines.append(f"error: {e}")
    return lines


def import_set(text: str, filename: str = "") -> tuple[str, list[str]]:
    """A set's JSON brought back (a file kept elsewhere): saved in output/print/custom
    (the same set already there is reused), then included. Returns its name and lines;
    raises ValueError (the set saved, not included) if its IDs clash."""
    try:
        d = check_set(json.loads(text))
    except json.JSONDecodeError as e:
        raise ValueError(f"not a JSON file: {e}") from None
    base = re.sub(r"[^\w .+-]", "_", (d.get("name") or Path(filename).name.removesuffix(SET_SUFFIX)
                                      .removesuffix(".json") or "imported")).strip() or "imported"
    name = None
    for path in sorted(custom_dir().glob(base + "*" + SET_SUFFIX)) if custom_dir().is_dir() else []:
        try:
            have = check_set(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if set_ids(have) == set_ids(d) and have.get("sizes_mm") == d.get("sizes_mm") and have.get("boards") == d.get("boards"):
            name = path.name[:-len(SET_SUFFIX)]  # the same set: reuse it
            break
    lines = []
    if name is None:
        name = _unused_stem(base, pdf=False)  # its own PDF may be here
        custom_dir().mkdir(parents=True, exist_ok=True)
        _set_path(name).write_text(json.dumps({**d, "name": name}, indent=1), encoding="utf-8")
        lines.append(f"imported set {name} (IDs {_id_text(set_ids(d))})")
    else:
        lines.append(f"set {name} is here already (the same IDs and sizes)")
    _touch(name)
    try:
        lines += include(name)
    except ValueError as e:
        raise ValueError(f"{lines[0]}; it is in the recent sets, not included: {e}") from None
    return name, lines


def renumber(name: str) -> tuple[Path, list[str]]:
    """The set made again on IDs free now (a new PDF: print it; the old print keeps its IDs)."""
    d = load_set(name)
    make = d.get("make") or {}
    paper = d.get("paper", "letter")
    if make.get("type") == "board":
        return make_board(NEW_BOARD, make["square_mm"], paper, make["columns"], make["rows"], make["marker_mm"])
    if make.get("type") == "markers":
        return make_markers(make["sizes"], make["pages"], paper)
    raise ValueError(f"set {name} doesn't say how it was made: it can't be renumbered")


def _unused_stem(stem: str, pdf: bool = True) -> str:
    """A file stem in custom/ not taken by another set (or PDF): stem, stem_2, ..."""
    n, out = 1, stem
    while (pdf and (custom_dir() / (out + ".pdf")).exists()) or (custom_dir() / (out + SET_SUFFIX)).exists():
        n += 1
        out = f"{stem}_{n}"
    return out


def _write_set(pdf: Path, about: str, paper: str, sizes: dict[int, float] | None = None,
               boards: list[BoardSpec] | None = None, make: dict | None = None) -> None:
    """A set's JSON next to its PDF; included at once (its IDs were free)."""
    name = pdf.stem
    d = {"format": 1, "kind": SET_KIND, "name": name, "dictionary": MARKER_DICTIONARY_NAME, "about": about,
         "paper": paper, "made": time.strftime("%Y-%m-%d %H:%M:%S"),
         "sizes_mm": {str(k): v for k, v in sorted((sizes or {}).items())},
         "boards": [asdict(b) for b in boards or []], "make": make or {}}
    _set_path(name).write_text(json.dumps(d, indent=1), encoding="utf-8")
    _included.append(name)
    _touch(name)


def extra_boards() -> list[BoardSpec]:
    """The boards of the included sets."""
    return [BoardSpec(**b) for n in included_sets() for b in load_set(n).get("boards") or []]


# -- loose markers -------------------------------------------------------------------------------
def extra_sizes() -> dict[int, float]:
    """The loose markers of the included sets: ID -> side (mm)."""
    return {int(k): float(v) for n in included_sets() for k, v in (load_set(n).get("sizes_mm") or {}).items()}


def first_set_id() -> int:
    """Sets take IDs after the preset loose markers (and never the boards')."""
    from .refmap import preset_loose_sizes

    have = [i for i in preset_loose_sizes() if i >= FIRST_LOOSE_ID]
    return max(have) + 1 if have else FIRST_LOOSE_ID


def free_start(count: int) -> int | None:
    """The first of `count` IDs in a row that no included set uses (None: not enough)."""
    from .markersheet import MAX_ID

    used = {i for n in included_sets() for i in set_ids(load_set(n))}
    start = first_set_id()
    while start + count - 1 <= MAX_ID:
        clash = [i for i in range(start, start + count) if i in used]
        if not clash:
            return start
        start = clash[-1] + 1
    return None


def _free_text() -> str:
    from .markersheet import MAX_ID

    used = {i for n in included_sets() for i in set_ids(load_set(n))}
    free = [i for i in range(first_set_id(), MAX_ID + 1) if i not in used]
    return (f"free now: {_id_text(free)}" if free else "none free now") + " (leave a set out to free its IDs)"


def next_marker_id() -> int:
    """The first free ID (for the page's hint)."""
    from .markersheet import MAX_ID

    return free_start(1) or MAX_ID + 1


def make_markers(sizes: list[float], pages: int = 1, paper: str = "letter") -> tuple[Path, list[str]]:
    """Sheets of new loose markers (one size per page, `pages` pages of each size), IDs
    after the last printed one; their sizes are recorded for the maps."""
    from .markersheet import MAX_ID, layout, sheet_pages

    if paper not in PAPERS:
        raise ValueError(f"paper: one of {', '.join(PAPERS)}")
    try:
        sizes = [float(s) for s in sizes]
    except (TypeError, ValueError):
        raise ValueError("sizes: numbers (mm)") from None
    if not sizes or len(sizes) > 10 or not all(math.isfinite(s) and 10.0 <= s <= 400.0 for s in sizes):
        raise ValueError("sizes: 1 to 10 marker sizes, 10 to 400 mm each")
    if len(set(sizes)) != len(sizes):
        raise ValueError("each size once (more pages: pages per size)")
    pages = int(pages)
    if not 1 <= pages <= 10:
        raise ValueError("pages per size: 1 to 10")
    page = PAPERS[paper]
    for s in sizes:
        if layout(s, page)[0] == 0:
            raise ValueError(f"a {s:g} mm marker doesn't fit on {paper} paper with its white border")
    count = sum(math.prod(layout(s, page)) * pages for s in sizes)
    first = free_start(count)
    if first is None:
        raise ValueError(f"not enough marker IDs left: {count} needed in a row, {_free_text()}; "
                         "fewer pages or larger markers")
    sheets, by_id = sheet_pages(tuple(sizes), first, {s: pages for s in sizes}, page=page)
    ids = sorted(by_id)
    out = custom_dir() / (_unused_stem(f"markers_{ids[0]}-{ids[-1]}_{paper}") + ".pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    write_pdf(out, sheets)
    per = ", ".join(f"{s:g} mm: {sum(1 for v in by_id.values() if v == s)}" for s in sizes)
    about = f"loose markers {ids[0]}-{ids[-1]} ({per}), {paper}"
    out.with_suffix(".about.txt").write_text(about, encoding="utf-8")
    _write_set(out, about, paper, sizes=by_id, make={"type": "markers", "sizes": sizes, "pages": pages})
    return out, [f"wrote {out}: {about}",
                 f"a set ({out.stem}{SET_SUFFIX}, download it to keep it), included now: Digitize learns them "
                 "like the printed ones; print at 100 % and check the 100 mm bar"]
