"""Layout capture tests LY-01..LY-06 (plans/P2.md section 6.2, 12.3; PRD E7).

Native-text tests stub the OCR engine out (``ocr_image`` returns no boxes) so they run in seconds; the native
text path does not read the OCR result except to compare lengths, and a stub that finds nothing selects it.
"""

from __future__ import annotations

import io
from pathlib import Path

import fitz
import pytest

from app.services import ocr_service
from app.services.preprocessor import run_ocr, run_ocr_with_layout
from app.services.review.layout import DocumentLayout, align_native_lines, LayoutLine

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "eval_golden"
DEV_NATIVE = ROOT / "eval" / "corpus" / "dev" / "native"


@pytest.fixture
def no_ocr(monkeypatch):
    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])


def _old_lines_from_boxes(ocr_lines):
    """The pre-P2 implementation, copied verbatim, as the oracle for LY-01."""
    boxes = []
    for item in ocr_lines:
        bbox = item.get("bbox")
        if not bbox:
            continue
        xs = [float(pt[0]) for pt in bbox]
        ys = [float(pt[1]) for pt in bbox]
        boxes.append((min(xs), max(xs), (min(ys) + max(ys)) / 2.0, max(ys) - min(ys), item["text"]))
    if not boxes:
        return " ".join(item.get("text", "") for item in ocr_lines)
    heights = sorted(b[3] for b in boxes if b[3] > 0) or [10.0]
    median_h = heights[len(heights) // 2]
    rows = []
    for box in sorted(boxes, key=lambda b: b[2]):
        if rows and abs(box[2] - (sum(b[2] for b in rows[-1]) / len(rows[-1]))) <= median_h * 0.5:
            rows[-1].append(box)
        else:
            rows.append([box])
    out = []
    for row in rows:
        row.sort(key=lambda b: b[0])
        parts = [row[0][4]]
        for prev, cur in zip(row, row[1:]):
            gap = cur[0] - prev[1]
            parts.append(("   " if gap > median_h * 2.0 else " ") + cur[4])
        out.append("".join(parts))
    return "\n".join(out)


def _box(text, x0, y0, x1, y1, conf=0.99):
    return {"text": text, "confidence": conf, "bbox": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}


BOX_SETS = [
    [],
    [{"text": "no bbox"}],
    [_box("Hb", 10, 10, 40, 30), _box("14.2", 200, 11, 240, 31), _box("g/dL", 250, 10, 290, 30)],
    [_box("Na", 10, 60, 40, 80), _box("139", 60, 62, 90, 82), _box("K", 10, 10, 20, 30), _box("4.2", 60, 12, 90, 32)],
    [_box("A", 5, 5, 15, 15), _box("B", 500, 5, 510, 15), _box("C", 20, 100, 30, 110)],
    [_box("one", 0, 0, 30, 20), {"text": "skipped"}, _box("two", 40, 1, 70, 21)],
]


@pytest.mark.parametrize("boxes", BOX_SETS)
def test_ly01_lines_from_boxes_identical_to_pre_p2(boxes):
    assert ocr_service.lines_from_boxes(boxes) == _old_lines_from_boxes(boxes)


def test_ly02_ocr_line_bbox_is_union_of_boxes_in_points():
    # three boxes on one line, 200 dpi pixels; points = pixels * 72 / 200 = * 0.36
    boxes = [_box("Hb", 100, 200, 150, 230), _box("14.2", 400, 205, 470, 236), _box("g/dL", 500, 198, 560, 229)]
    page = ocr_service._ocr_page_layout(1, boxes, width=595.0, height=842.0, unit="pt", scale=72 / 200)
    assert len(page.lines) == 1
    line = page.lines[0]
    # union: x 100..560, y 198..236  ->  *0.36
    assert line.bbox == pytest.approx((36.0, 71.28, 201.6, 84.96))
    assert [t.text for t in line.tokens] == ["Hb", "14.2", "g/dL"]
    assert line.min_conf == pytest.approx(0.99)


@pytest.mark.parametrize("sample", ["D043", "D071", "D203"])
def test_ly03_native_alignment_complete_on_golden(no_ocr, sample):
    out, layout = run_ocr_with_layout(str(GOLDEN / f"{sample}.native.pdf"))
    assert layout.kind == "pdf" and layout.pages
    missing = [p.text for p in layout.physical if p.line is None]
    assert not missing, missing[:5]
    assert all(p.page in {pg.n for pg in layout.pages} for p in layout.physical)
    # physical numbering is exactly the non-empty stripped lines of the report text
    assert [p.text for p in layout.physical] == [ln.strip() for ln in out.raw_text.splitlines() if ln.strip()]


def test_ly03_native_alignment_complete_on_first_40_dev_native(no_ocr):
    files = sorted(DEV_NATIVE.glob("*.pdf"))[:40]
    if not files:
        pytest.skip("dev corpus not present")
    bad = {}
    for f in files:
        _, layout = run_ocr_with_layout(str(f))
        missing = [p.text for p in layout.physical if p.line is None]
        if missing:
            bad[f.name] = missing[:3]
    assert not bad, bad


def test_ly04_rotated_page_bbox_covers_the_text(no_ocr, tmp_path):
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    src = tmp_path / "plain.pdf"
    c = canvas.Canvas(str(src))
    c.setFont("Helvetica", 14)
    c.drawString(60, 700, "Haemoglobin 14.2 g/dL 13.0 - 17.0")
    c.save()
    doc = fitz.open(str(src))
    doc[0].set_rotation(90)
    rot = tmp_path / "rot90.pdf"
    doc.save(str(rot))
    doc.close()

    _, layout = run_ocr_with_layout(str(rot))
    page = layout.pages[0]
    assert page.rotation == 90
    line = next(p.line for p in layout.physical if "Haemoglobin" in p.text)
    assert line is not None
    x0, y0, x1, y1 = line.bbox
    d = fitz.open(str(rot))
    pg = d[0]
    # displayed page of a 90-degree rotation is landscape and the stored geometry lives in that space
    assert page.width == pytest.approx(pg.rect.width) and page.width > page.height
    pix = pg.get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False)
    dark = 0
    for x in range(int(x0), int(x1) + 1):
        for y in range(int(y0), int(y1) + 1):
            if x < pix.width and y < pix.height and sum(pix.pixel(x, y)[:3]) < 300:
                dark += 1
    assert dark > 20
    # back to unrotated page space: the text box contains the value
    r = fitz.Rect(line.bbox) * pg.derotation_matrix
    r.normalize()
    assert "14.2" in pg.get_textbox(r)
    d.close()


CSV_BODY = (
    "Report: fictional\n"                       # line 1
    "\n"                                         # line 2 (blank)
    "Test,Result,Unit,Reference\n"               # line 3 (header)
    "Haemoglobin,14.2,g/dL,13.0-17.0\n"          # line 4
    "\n"                                         # line 5
    "Serum Potassium,4.2,mmol/L,3.5-5.1\n"       # line 6
    "Note,see 12 other,,\n"                      # line 7 (leftover: digits, not a result)
)


def test_ly05_csv_row_meta_and_identical_rows(tmp_path):
    from app.services.lab_engine.tokenizer import parse_report_text

    f = tmp_path / "r.csv"
    f.write_text(CSV_BODY)
    plain = run_ocr(str(f)).raw_text
    meta, layout = run_ocr_with_layout(str(f))
    assert "@row=" not in plain                     # the untraced reader is byte-identical to before
    assert layout.kind == "csv"
    lines = meta.raw_text.splitlines()
    canon = [ln for ln in lines if ln.startswith("Haemoglobin") or ln.startswith("Serum Potassium")]
    assert canon[0].endswith("@row=4") and canon[1].endswith("@row=6")
    assert any(ln.endswith("@row=7") for ln in lines)   # leftover lines carry it too
    # physical line N of the file is what @row=N names
    physical = CSV_BODY.splitlines()
    assert physical[4 - 1].startswith("Haemoglobin") and physical[6 - 1].startswith("Serum Potassium")
    rows_a, unread_a, warn_a = parse_report_text(plain)
    rows_b, unread_b, warn_b = parse_report_text(meta.raw_text)
    strip = lambda rs: [(r.name, r.value, r.unit, r.ref_low, r.ref_high, r.printed_flag) for r in rs]  # noqa: E731
    assert strip(rows_a) == strip(rows_b) == [("Haemoglobin", 14.2, "g/dL", 13.0, 17.0, None),
                                              ("Serum Potassium", 4.2, "mmol/L", 3.5, 5.1, None)]
    assert unread_a == unread_b and warn_a == warn_b


def test_ly06_exif_orientation_applied_to_layout_size(no_ocr, tmp_path):
    from PIL import Image

    img = Image.new("RGB", (200, 100), "white")        # landscape pixels
    exif = Image.Exif()
    exif[0x0112] = 6                                    # rotate 90 CW to display: becomes 100 x 200 portrait
    f = tmp_path / "photo.jpg"
    img.save(f, exif=exif)
    out, layout = run_ocr_with_layout(str(f))
    page = layout.pages[0] if layout.pages else None
    result = ocr_service.extract_text_from_image(str(f))
    lay = result["layout"]
    assert (lay.width, lay.height, lay.unit) == (100.0, 200.0, "px")
    assert page is None or (page.width, page.height) == (100.0, 200.0)


def test_align_skips_at_most_lookahead_and_gives_none_when_unmatched():
    mk = lambda t: LayoutLine(t, (0, 0, 1, 1))  # noqa: E731
    layout = [mk("a"), mk("b"), mk("c")]
    got = align_native_lines(["a", "zzz", "c"], layout)
    assert got[0] is layout[0] and got[1] is None and got[2] is layout[2]


def test_document_layout_without_matching_pages_keeps_lines_but_no_geometry():
    doc = DocumentLayout.build("pdf", "x 1\ny 2", ["different"], [None])
    assert [p.text for p in doc.physical] == ["x 1", "y 2"] and all(p.line is None for p in doc.physical)
    assert doc.locate([0, 1]).bbox is None


# ── P3 T04: visual lines (plans/P3.md section 4.1, LY-P3-01..08) ─────────────────────────────────────────────────
# Expectations are hand-derived from how a table is printed, never read from the code's output.

from app.services.review.layout import build_visual_lines  # noqa: E402


def _w(text, x0, y0, x1=None, y1=None, conf=1.0):
    """A word box: 9 pt text is about 10 pt tall; width 5 pt per character unless given."""
    return (text, (x0, y0, x1 if x1 is not None else x0 + 5.0 * len(text), y1 if y1 is not None else y0 + 10.0), conf)


def test_ly_p3_01_one_printed_table_row_is_one_line_with_three_space_cell_breaks():
    # "Hemoglobin | 14.2 | g/dL | 13.0 - 17.0" printed at x = 40 / 200 / 260 / 330; "13.0 - 17.0" is one cell
    toks = [_w("Hemoglobin", 40, 100), _w("14.2", 200, 100), _w("g/dL", 260, 100), _w("13.0", 330, 100),
            _w("-", 355, 100, 360), _w("17.0", 365, 100)]
    lines = build_visual_lines(toks, page=1, unit="pt")
    assert len(lines) == 1
    assert lines[0].text == "Hemoglobin   14.2   g/dL   13.0 - 17.0"
    assert [c.text for c in lines[0].cells] == ["Hemoglobin", "14.2", "g/dL", "13.0 - 17.0"]


def test_ly_p3_02_baseline_jitter_inside_a_row_never_merges_adjacent_rows():
    # row pitch 12 pt (text 10 pt tall); words of one row differ by 1 pt in y
    toks = [_w("Na", 40, 100), _w("139", 200, 101), _w("K", 40, 112), _w("4.2", 200, 111), _w("Cl", 40, 124),
            _w("101", 200, 125)]
    lines = build_visual_lines(toks, page=1, unit="pt")
    assert [ln.text for ln in lines] == ["Na   139", "K   4.2", "Cl   101"]


def test_ly_p3_03_a_raised_superscript_stays_in_its_cell_and_line():
    # "x10" with a raised "3" 6 pt higher (a separate, smaller text object): one cell "x10³", then "/uL"
    toks = [_w("WBC", 40, 100), _w("x10", 200, 100), _w("3", 215, 95, 220, 103), _w("/uL", 222, 100),
            _w("7.2", 300, 100)]
    lines = build_visual_lines(toks, page=1, unit="pt", attach_superscripts=True)
    assert len(lines) == 1
    assert [c.text for c in lines[0].cells][1].startswith("x10³")
    assert lines[0].text.split("   ")[0] == "WBC" and lines[0].text.split("   ")[-1] == "7.2"


def test_ly_p3_04_two_tables_side_by_side_are_one_line_with_cells_in_x_order():
    left = [_w("Hb", 40, 100), _w("14.2", 120, 100)]
    right = [_w("Na", 320, 100), _w("139", 400, 100)]
    lines = build_visual_lines(right + left, page=1, unit="pt")
    assert len(lines) == 1
    assert [c.text for c in lines[0].cells] == ["Hb", "14.2", "Na", "139"]


def test_ly_p3_05_a_rotated_native_page_gives_boxes_in_displayed_space(tmp_path):
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    src = tmp_path / "plain.pdf"
    c = canvas.Canvas(str(src))
    c.setFont("Helvetica", 12)
    c.drawString(60, 700, "Sodium")
    c.drawString(200, 700, "139")
    c.drawString(60, 680, "Potassium")
    c.drawString(200, 680, "4.2")
    c.save()
    doc = fitz.open(str(src))
    doc[0].set_rotation(90)
    rot = tmp_path / "rot.pdf"
    doc.save(str(rot))
    doc.close()
    d = fitz.open(str(rot))
    layout = ocr_service._native_page_layout(1, d[0])
    # displayed page is landscape; both printed rows are still two visual lines, each with its two cells
    assert layout.width > layout.height and layout.rotation == 90
    assert sorted(ln.text.replace("   ", " ") for ln in layout.lines) == ["Potassium 4.2", "Sodium 139"]
    for ln in layout.lines:
        x0, y0, x1, y1 = ln.bbox
        assert 0 <= x0 < x1 <= layout.width and 0 <= y0 < y1 <= layout.height
    d.close()


def _tilted_box(text, x, y, w, h, deg):
    """A PaddleOCR-style 4-point polygon of a box whose top-left corner is (x, y), tilted by ``deg`` about it."""
    import math

    t = math.radians(deg)
    pts = [(0, 0), (w, 0), (w, h), (0, h)]
    quad = [[x + px * math.cos(t) - py * math.sin(t), y + px * math.sin(t) + py * math.cos(t)] for px, py in pts]
    return {"text": text, "confidence": 0.98, "bbox": quad}


def test_ly_p3_06_ocr_boxes_of_a_page_skewed_two_degrees_group_into_the_printed_rows():
    # three printed rows 40 px apart, name at x=40 and value at x=1000; at 2 degrees the right end is
    # 960 * tan(2 deg) = 33 px lower than the left end, which is almost a whole row pitch
    boxes = []
    rows = [("Sodium", "139"), ("Potassium", "4.2"), ("Chloride", "101")]
    for i, (name, val) in enumerate(rows):
        y = 100 + 40 * i
        boxes.append(_tilted_box(name, 40, y, 120, 24, 2.0))
        boxes.append(_tilted_box(val, 1000, y, 60, 24, 2.0))
    text = ocr_service.lines_from_boxes(boxes)
    assert [ln.split("   ") for ln in text.splitlines()] == [["Sodium", "139"], ["Potassium", "4.2"],
                                                              ["Chloride", "101"]]


def test_ly_p3_07_row_bbox_is_the_union_of_its_boxes_in_the_input_frame_even_when_skewed():
    boxes = [_tilted_box("Sodium", 40, 100, 120, 24, 2.0), _tilted_box("139", 1000, 100, 60, 24, 2.0)]
    page = ocr_service._ocr_page_layout(1, boxes, width=1200.0, height=900.0, unit="px", scale=1.0)
    assert len(page.lines) == 1
    xs = [p[0] for b in boxes for p in b["bbox"]]
    ys = [p[1] for b in boxes for p in b["bbox"]]
    assert page.lines[0].bbox == pytest.approx((min(xs), min(ys), max(xs), max(ys)))


def test_ly_p3_08_physical_line_i_is_visual_line_i_even_for_identical_texts():
    from app.services.review.layout import PageLayout

    toks = [_w("Total", 40, 100), _w("5", 200, 100), _w("Total", 40, 120), _w("5", 200, 120)]
    lines = build_visual_lines(toks, page=1, unit="pt")
    page = PageLayout(1, 595.0, 842.0, "pt", "text", lines=list(lines))
    text = "\n".join(ln.text for ln in lines)
    doc = DocumentLayout.build("pdf", text, [text], [page])
    assert [p.line for p in doc.physical] == list(lines)
    assert doc.physical[1].line is lines[1]           # the second "Total   5" is the second line, not the first
    assert doc.locate([1]).bbox == lines[1].bbox
