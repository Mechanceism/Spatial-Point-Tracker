"""What can be printed, for the UI's Boards window: the files already made (boards,
loose markers, wand templates) to download, and new ones made with chosen sizes.

- **A board** (the reference or the target layout) with another square size or paper.
  It has the **same marker IDs** as the printed board of that layout: use one of them
  at a time, and give its square size in the job's settings (reference square).
- **Loose markers** of chosen sizes: new IDs, after the last one printed so far
  (DICT_5X5_250 ends at 249), recorded in ``extra_markers.json`` next to the printed
  sheet's JSON so reference maps and Digitize know their sizes.

New files go to ``output/print/custom/``.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from . import paths
from .boards import REFERENCE, TARGET
from .markermap import FIRST_LOOSE_ID, MARKER_DICTIONARY_NAME
from .pdf import write_pdf

# Paper, mm (width, height): portrait for marker sheets; boards are printed landscape.
PAPERS = {"letter": (215.9, 279.4), "a4": (210.0, 297.0), "tabloid": (279.4, 431.8), "a3": (297.0, 420.0)}
BOARD_LAYOUTS = {"reference": REFERENCE, "target": TARGET}
EXTRA_MARKERS = "extra_markers.json"
DOWNLOAD_SUFFIXES = {".pdf": "application/pdf", ".png": "image/png", ".json": "application/json"}
ABOUT = {
    "print_all_letter.pdf": "everything: both boards and every loose marker (letter)",
    "boards/boards_letter.pdf": "the reference board (7 x 5, 30 mm) and the target board (5 x 4, 25 mm)",
    "boards/boards_a4.pdf": "the reference and target boards (A4)",
    "boards/reference_preview.png": "picture of the reference board",
    "boards/target_preview.png": "picture of the target board",
    "markers/loose_markers.pdf": "the loose markers, 165 to 25 mm (IDs 100 on)",
    "markers/loose_markers.json": "the loose markers' sizes by ID (what maps use)",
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
        out.append({"path": rel, "name": p.name, "group": rel.split("/")[0] if "/" in rel else "all",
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


def make_board(layout: str, square_mm: float, paper: str = "letter") -> tuple[Path, list[str]]:
    """A board of the reference or target layout with another square size (the marker in
    its square as on the printed one). Returns the PDF and what to know about it."""
    from .printable import board_page

    if layout not in BOARD_LAYOUTS:
        raise ValueError(f"layout: one of {', '.join(BOARD_LAYOUTS)}")
    if paper not in PAPERS:
        raise ValueError(f"paper: one of {', '.join(PAPERS)}")
    square_mm = float(square_mm)
    if not math.isfinite(square_mm) or not 5.0 <= square_mm <= 200.0:
        raise ValueError("square size: 5 to 200 mm")
    spec = BOARD_LAYOUTS[layout].scaled(square_mm)
    w, h = spec.size_mm
    if not board_fits(w, h, paper):
        biggest = max((s for s in (x / 2 for x in range(10, 401)) if board_fits(
            *BOARD_LAYOUTS[layout].scaled(s).size_mm, paper)), default=0.0)
        raise ValueError(f"a {w:g} x {h:g} mm board doesn't fit on {paper} paper with its scale bars: "
                         f"up to {biggest:g} mm squares there (or larger paper)")
    out = custom_dir() / f"{layout}_{_slug(square_mm)}mm_{paper}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_pdf(out, [board_page(spec, paper)])
    ids = spec.ids
    about = (f"{layout} board, {spec.squares_x} x {spec.squares_y} squares of {square_mm:g} mm "
             f"({w:g} x {h:g} mm), IDs {ids[0]}-{ids[-1]}, {paper}")
    out.with_suffix(".about.txt").write_text(about, encoding="utf-8")
    lines = [f"wrote {out}: {about}",
             f"same marker IDs as the printed {layout} board: use one of them at a time, and give "
             f"{square_mm:g} mm as the reference square in the job's settings (measure the print: "
             f"{spec.squares_x - 2} squares across = {(spec.squares_x - 2) * square_mm:g} mm)"]
    if layout == "reference":
        lines.append("reference maps assume the printed 30 mm board: map again with this one, or keep it apart")
    return out, lines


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
    meta = Path(paths.MARKERS_PRINT) / EXTRA_MARKERS
    known = extra_sizes()
    known.update(by_id)
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"format": 1, "dictionary": MARKER_DICTIONARY_NAME,
                                "sizes_mm": {str(k): v for k, v in sorted(known.items())}}, indent=1),
                    encoding="utf-8")
    per = ", ".join(f"{s:g} mm: {sum(1 for v in by_id.values() if v == s)}" for s in sizes)
    about = f"loose markers {ids[0]}-{ids[-1]} ({per}), {paper}"
    out.with_suffix(".about.txt").write_text(about, encoding="utf-8")
    return out, [f"wrote {out}: {about}",
                 f"their sizes are recorded ({meta.name}): Digitize learns them like the printed ones; "
                 "print at 100 % and check the 100 mm bar"]
