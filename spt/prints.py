"""What can be printed, for the UI's Boards window: the files already made (boards,
loose markers, wand templates) to download, and new ones made with chosen sizes.

- **A board** (the reference or the target layout) with another square size or paper.
  It has the **same marker IDs** as the printed board of that layout: use one of them
  at a time, and give its square size in the job's settings (reference square).
- **A new board**: its own grid (columns x rows of squares), square and marker size,
  with new IDs (DICT_5X5_250, taken from the same pool as new loose markers), recorded
  in ``extra_markers.json`` so reference maps and Digitize learn it as a piece.
- **Loose markers** of chosen sizes: new IDs, after the last one printed so far
  (DICT_5X5_250 ends at 249), recorded in ``extra_markers.json`` next to the printed
  sheet's JSON so reference maps and Digitize know their sizes.

New files go to ``output/print/custom/``.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict
from pathlib import Path

import cv2

from . import paths
from .boards import REFERENCE, TARGET, BoardSpec
from .markermap import FIRST_LOOSE_ID, MARKER_DICTIONARY_NAME
from .pdf import write_pdf

# Paper, mm (width, height): portrait for marker sheets; boards are printed landscape.
PAPERS = {"letter": (215.9, 279.4), "a4": (210.0, 297.0), "tabloid": (279.4, 431.8), "a3": (297.0, 420.0)}
BOARD_LAYOUTS = {"reference": REFERENCE, "target": TARGET}
NEW_BOARD = "new"  # make_board's layout for a board of its own grid and IDs
MARKER_RATIO = 0.72  # a new board's marker side / square side (as the printed boards)
EXTRA_MARKERS = "extra_markers.json"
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
    "markers/extra_markers.json": "the sizes and boards made here, by ID (what maps use)",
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
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in DOWNLOAD_SUFFIXES:
            continue
        rel = p.relative_to(root).as_posix()
        meta = _custom_about(p) if rel.startswith("custom/") else None
        group = "custom" if p.name == EXTRA_MARKERS else rel.split("/")[0] if "/" in rel else "all"
        out.append({"path": rel, "name": p.name, "group": group,
                    "bytes": p.stat().st_size, "about": meta or ABOUT.get(rel, "")})
    return out


def download_path(rel: str) -> Path:
    """The file a download asks for: only a listed file under output/print."""
    root = print_root().resolve()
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
    """A board to print. ``layout`` reference / target: that board with another square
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
        first = next_marker_id()
        spec = BoardSpec(f"board{first}", columns, rows, square_mm, round(marker_mm, 3), first,
                         dictionary=cv2.aruco.DICT_5X5_250)
        if spec.ids[-1] > MAX_ID:
            raise ValueError(f"not enough marker IDs left: a {columns} x {rows} board has {spec.marker_count} "
                             f"markers, {max(0, MAX_ID - first + 1)} IDs are left ({first}-{MAX_ID})")
    else:
        spec = BOARD_LAYOUTS[layout].scaled(square_mm)
    w, h = spec.size_mm
    if not board_fits(w, h, paper):
        raise ValueError(f"too big for {paper} paper: {spec.squares_x} x {spec.squares_y} squares of {square_mm:g} mm "
                         f"is {w:g} x {h:g} mm (with its scale bars it needs more); {_fit_hint(spec, paper)}")
    ids = spec.ids
    out = custom_dir() / (f"{spec.name}_{spec.squares_x}x{spec.squares_y}_{_slug(square_mm)}mm_{paper}.pdf"
                          if layout == NEW_BOARD else f"{layout}_{_slug(square_mm)}mm_{paper}.pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    write_pdf(out, [board_page(spec, paper)])
    what = f"new board {spec.name}" if layout == NEW_BOARD else f"{layout} board"
    about = (f"{what}, {spec.squares_x} x {spec.squares_y} squares of {square_mm:g} mm, markers {spec.marker_mm:g} mm "
             f"({w:g} x {h:g} mm), IDs {ids[0]}-{ids[-1]}, {paper}")
    out.with_suffix(".about.txt").write_text(about, encoding="utf-8")
    check = (f"measure the print: {spec.squares_x - 2} squares across = {(spec.squares_x - 2) * square_mm:g} mm")
    if layout == NEW_BOARD:
        _record(boards=[spec])
        return out, [f"wrote {out}: {about}",
                     f"its own marker IDs, recorded ({EXTRA_MARKERS}): Digitize learns it as a reference piece "
                     f"like the printed ones (the {spec.name} board); {check}"]
    lines = [f"wrote {out}: {about}",
             f"same marker IDs as the printed {layout} board: use one of them at a time, and give "
             f"{square_mm:g} mm as the reference square in the job's settings ({check})"]
    if layout == "reference":
        lines.append("reference maps assume the printed 30 mm board: map again with this one, or keep it apart")
    return out, lines


def extra_boards() -> list[BoardSpec]:
    """New boards made here (``make_board(new)``)."""
    meta = Path(paths.MARKERS_PRINT) / EXTRA_MARKERS
    if not meta.exists():
        return []
    return [BoardSpec(**b) for b in json.loads(meta.read_text(encoding="utf-8")).get("boards", [])]


def _record(sizes: dict[int, float] | None = None, boards: list[BoardSpec] | None = None) -> None:
    """Add new loose markers / boards to extra_markers.json."""
    meta = Path(paths.MARKERS_PRINT) / EXTRA_MARKERS
    known = extra_sizes()
    known.update(sizes or {})
    have = {b.name: b for b in extra_boards()}
    have.update({b.name: b for b in boards or []})
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"format": 1, "dictionary": MARKER_DICTIONARY_NAME,
                                "sizes_mm": {str(k): v for k, v in sorted(known.items())},
                                "boards": [asdict(b) for b in have.values()]}, indent=1), encoding="utf-8")


# -- loose markers -------------------------------------------------------------------------------
def extra_sizes() -> dict[int, float]:
    """Loose markers made here (not on the printed sheet): ID -> side (mm)."""
    meta = Path(paths.MARKERS_PRINT) / EXTRA_MARKERS
    if not meta.exists():
        return {}
    return {int(k): float(v) for k, v in json.loads(meta.read_text(encoding="utf-8"))["sizes_mm"].items()}


def next_marker_id() -> int:
    from .refmap import loose_sizes

    have = [i for i in loose_sizes() if i >= FIRST_LOOSE_ID]
    have += [int(b.ids[-1]) for b in extra_boards()]  # new boards take IDs from the same pool
    return max(have) + 1 if have else FIRST_LOOSE_ID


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
    first = next_marker_id()
    count = sum(math.prod(layout(s, page)) * pages for s in sizes)
    if first + count - 1 > MAX_ID:
        raise ValueError(f"not enough marker IDs left: {count} needed, {max(0, MAX_ID - first + 1)} left "
                         f"({first}-{MAX_ID}); fewer pages or larger markers")
    sheets, by_id = sheet_pages(tuple(sizes), first, {s: pages for s in sizes}, page=page)
    ids = sorted(by_id)
    out = custom_dir() / f"markers_{ids[0]}-{ids[-1]}_{paper}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_pdf(out, sheets)
    _record(sizes=by_id)
    meta = Path(paths.MARKERS_PRINT) / EXTRA_MARKERS
    per = ", ".join(f"{s:g} mm: {sum(1 for v in by_id.values() if v == s)}" for s in sizes)
    about = f"loose markers {ids[0]}-{ids[-1]} ({per}), {paper}"
    out.with_suffix(".about.txt").write_text(about, encoding="utf-8")
    return out, [f"wrote {out}: {about}",
                 f"their sizes are recorded ({meta.name}): Digitize learns them like the printed ones; "
                 "print at 100 % and check the 100 mm bar"]
