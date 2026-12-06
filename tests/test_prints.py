"""The Boards window's prints: downloads, boards of another size, new loose markers;
and the bend of boards on a curved monitor."""

import json

import pytest

from spt import paths, prints, refmap
from spt.display import curve_sag_mm, flat_width_mm, make_scene, scene_bend


@pytest.fixture
def printdir(tmp_path, monkeypatch):
    root = tmp_path / "print"
    monkeypatch.setattr(paths, "PRINT", root)
    monkeypatch.setattr(paths, "MARKERS_PRINT", root / "markers")
    (root / "markers").mkdir(parents=True)
    sizes = {str(i): 50.0 for i in range(100, 110)}
    (root / "markers" / "loose_markers.json").write_text(json.dumps({"format": 1, "sizes_mm": sizes}))
    (root / "markers" / "loose_markers.pdf").write_bytes(b"%PDF-1.4 test")
    return root


def test_prints_are_listed_and_only_they_can_be_downloaded(printdir):
    (printdir / "notes.txt").write_text("not a print")
    listed = {f["path"]: f for f in prints.list_prints()}
    assert set(listed) == {"markers/loose_markers.json", "markers/loose_markers.pdf"}
    assert listed["markers/loose_markers.pdf"]["group"] == "markers" and listed["markers/loose_markers.pdf"]["about"]
    assert prints.download_path("markers/loose_markers.pdf").name == "loose_markers.pdf"
    for bad in ("notes.txt", "../print/notes.txt", "../../secret.pdf", "markers/none.pdf", ""):
        with pytest.raises((FileNotFoundError, ValueError)):
            prints.download_path(bad)


def test_a_board_of_another_size_and_one_too_big_for_the_paper(printdir):
    out, lines = prints.make_board("reference", 20, "a4")
    assert out.name == "reference_20mm_a4.pdf" and out.read_bytes().startswith(b"%PDF")
    assert "same marker IDs" in lines[1] and "IDs 0-16" in lines[0]
    assert any(f["path"] == "custom/reference_20mm_a4.pdf" and "20 mm" in f["about"] for f in prints.list_prints())
    with pytest.raises(ValueError, match="too big for letter paper.*squares up to 32 mm"):
        prints.make_board("reference", 40, "letter")
    assert prints.make_board("reference", 40, "tabloid")[0].exists()  # larger paper
    with pytest.raises(ValueError):
        prints.make_board("probe", 20)


def test_new_loose_markers_get_new_ids_and_maps_know_their_size(printdir):
    assert prints.next_marker_id() == 110
    out, lines = prints.make_markers([90, 35], pages=1)
    assert out.name.startswith("markers_110-") and out.exists()
    sizes = refmap.loose_sizes()
    assert sizes[110] == 90.0 and sizes[111] == 90.0 and sizes[100] == 50.0
    assert max(sizes) == prints.next_marker_id() - 1 and sizes[max(sizes)] == 35.0
    assert f"m{max(sizes)}" in refmap.catalog().elements  # Digitize can learn it
    second, _ = prints.make_markers([25], pages=1)  # after those
    assert int(second.name.split("_")[1].split("-")[0]) == max(sizes) + 1
    with pytest.raises(ValueError, match="IDs left"):
        prints.make_markers([25], pages=10)
    with pytest.raises(ValueError):
        prints.make_markers([5])


def test_boards_bend_on_a_curved_monitor():
    assert curve_sag_mm(200, 0) == 0.0 and flat_width_mm(0) == float("inf")
    assert curve_sag_mm(200, 1800) == pytest.approx(200 ** 2 / (8 * 1800), rel=0.01)
    assert curve_sag_mm(flat_width_mm(1800), 1800) == pytest.approx(0.05)
    bend = scene_bend(make_scene(2560, 1440, 0.233, "measure"), 1800)
    assert [b["board"] for b in bend] == ["reference", "target"] and all(b["level"] == "bad" for b in bend)
    assert all(b["level"] == "ok" for b in scene_bend(make_scene(2560, 1440, 0.233, "measure"), 1e7))


def test_a_new_board_of_its_own_grid_gets_new_ids_and_is_a_reference_piece(printdir):
    out, lines = prints.make_board("new", 25, "letter", columns=6, rows=4)
    assert out.exists() and "board110" in out.name and "IDs 110-121" in lines[0]  # 12 markers, after 100-109
    assert prints.next_marker_id() == 122  # the next markers or boards come after it
    spec = prints.extra_boards()[0]
    assert (spec.squares_x, spec.squares_y, spec.square_mm, spec.marker_mm) == (6, 4, 25.0, 18.0)
    cat = refmap.catalog()
    assert "b:board110" in cat.elements and cat.elements["b:board110"].board["first_id"] == 110
    assert prints.make_markers([50])[0].name.startswith("markers_122-")  # markers after the board
    with pytest.raises(ValueError, match="too big for letter paper.*up to 7 columns"):
        prints.make_board("new", 30, "letter", columns=12, rows=5)
    with pytest.raises(ValueError, match="marker size"):
        prints.make_board("new", 30, "letter", columns=4, rows=4, marker_mm=29)
    with pytest.raises(ValueError, match="IDs left"):
        prints.make_board("new", 5, "tabloid", columns=40, rows=40)
    with pytest.raises(ValueError, match="columns and rows"):
        prints.make_board("new", 30, columns=2, rows=5)


def test_a_new_board_is_found_in_a_picture_of_it(printdir):
    import cv2
    import numpy as np

    from spt.boards import render_raster
    from spt.detect import BoardDetector

    prints.make_board("new", 20, "letter", columns=5, rows=4)
    spec = prints.extra_boards()[0]
    img = cv2.copyMakeBorder(render_raster(spec, px_per_mm=8), 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=255)
    det = BoardDetector(spec).detect(img)
    assert det is not None and len(det) == spec.corner_count
