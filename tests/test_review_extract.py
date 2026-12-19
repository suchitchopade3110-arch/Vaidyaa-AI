"""Extraction tests EX-01..EX-08 (plans/P2.md section 6.1, 12.3).

``extract_report`` is the function the extraction task will call. The OCR engine is stubbed out for native PDFs
(``ocr_image`` finds nothing, so PyMuPDF's text is used), which keeps these fast and deterministic.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app import pipeline
from app.services import clinical_ner_service, ocr_service
from app.services.lab_engine.tokenizer import parse_lab_text_traced
from app.services.review.extract import NO_ROWS_WARNING, extract_report
from app.services.review.rules import review_verdict  # noqa: F401  (import check: rules are wired)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "eval_golden"


@pytest.fixture(autouse=True)
def native_only(monkeypatch):
    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    monkeypatch.setattr(clinical_ner_service, "_call_groq", _no_groq)


def _no_groq(*a, **k):
    raise RuntimeError("no network in tests")


def text_pdf(path, lines):
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    c = canvas.Canvas(str(path))
    for i, line in enumerate(lines):
        c.drawString(60, 780 - 16 * i, line)
    c.save()
    return str(path)


N1 = ["HAEMATOLOGY", "Haemoglobin 14.2 g/dL 13.0 - 17.0", "BIOCHEMISTRY", "Serum Sodium 139 mmol/L 135 - 145",
      "Serum Potassium 4.2 mmol/L 3.5 - 5.1", "Serum Creatinine 0.9 mg/dL 0.7 - 1.3",
      "Glucose Fasting 92 mg/dL 70 - 100", "Platelet Count 12000 /cumm 150000 - 450000",
      "Total Leucocyte Count 7.2 4.0 - 11.0"]

URINE_ONLY = ["URINE ROUTINE EXAMINATION", "Colour Pale yellow", "Specific Gravity 1.020", "Protein Nil",
              "Glucose Nil", "Ketones Absent", "Nitrite Negative", "Pus cells 1-2 /hpf"]


def test_ex01_native_golden_rows_have_provenance():
    out = extract_report(str(GOLDEN / "D043.native.pdf"), "lab", "male", 50)
    assert out.status == "ok" and out.file_kind == "pdf" and len(out.pages) == 2
    rows = [r for r in out.rows if r.kind == "row"]
    assert len(rows) >= 20
    for r in out.rows:
        assert r.source_page in (1, 2) and r.source_text and r.confidence in (1.0, 0.85)
        x0, y0, x1, y1 = r.source_bbox
        assert 0 <= x0 < x1 <= 595.3 and 0 <= y0 < y1 <= 841.9      # inside the A4 page, in points
    assert [r.row_index for r in out.rows] == list(range(len(out.rows)))


def test_ex02_rows_equal_the_preliminary_engine_rows(monkeypatch):
    seen = []
    real = pipeline.analyze_lab_rows
    monkeypatch.setattr(pipeline, "analyze_lab_rows", lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])
    out = extract_report(str(GOLDEN / "D043.native.pdf"), "lab", "male", 50)
    assert len(seen) == 1                                            # no urine in D043: one engine pass
    shown = [r for r in out.rows if r.kind == "row"]
    assert [r.name_raw for r in shown] == [s.display_name for s in seen[0].rows]
    assert [r.prelim_flag for r in shown] == [s.flag for s in seen[0].rows]


def test_ex03_urine_only_report_is_read_by_the_engine_not_the_legacy_reader(tmp_path):
    """P3 T09 (FR-2.9): the urine rows are engine rows read from the page; the legacy regex reader no longer proposes
    rows, so no row has origin legacy_urine or the NR-LEGACY-URINE code."""
    out = extract_report(text_pdf(tmp_path / "u.pdf", URINE_ONLY), "lab", None, None)
    rows = [r for r in out.rows if r.kind == "row"]
    assert rows, "precondition: the engine found urine rows"
    assert all(r.origin == "text" and r.specimen == "urine" for r in rows)
    assert not [r for r in rows if "NR-LEGACY-URINE" in r.review_codes]


def test_ex04_blood_plus_urine_rows_are_all_engine_rows_and_blood_rows_are_never_dropped(tmp_path):
    lines = ["HAEMATOLOGY", "Haemoglobin 6.1 g/dL 13.0 - 17.0", "Platelet Count 12000 /cumm 150000 - 450000",
             "BIOCHEMISTRY", "Serum Potassium 6.9 mmol/L 3.5 - 5.1", *URINE_ONLY]
    out = extract_report(text_pdf(tmp_path / "m.pdf", lines), "lab", "male", 50)
    names = {r.name_raw for r in out.rows if r.kind == "row"}
    assert {"Haemoglobin", "Platelet Count", "Serum Potassium"} <= names          # blood rows are never dropped
    assert all(r.origin != "legacy_urine" for r in out.rows)
    crit = {r.name_raw for r in out.rows if r.kind == "row" and r.prelim_flag and r.prelim_flag.startswith("CRITICAL")}
    assert {"Haemoglobin", "Serum Potassium", "Platelet Count"} <= crit
    assert all(r.needs_review for r in out.rows if r.name_raw in crit)
    assert not [r for r in out.rows if r.specimen == "urine" and (r.prelim_flag or "").startswith("CRITICAL")]


def test_ex05_no_text_means_no_rows_a_warning_and_review_all(tmp_path):
    out = extract_report(text_pdf(tmp_path / "e.pdf", ["Fictional Laboratory", "Patient report"]), "lab", "male", 40)
    assert out.status == "ok" and not [r for r in out.rows if r.kind == "row"]
    assert NO_ROWS_WARNING in out.warnings and out.review_all


def test_ex06_missing_file_fails_with_a_generic_code(tmp_path):
    out = extract_report(str(tmp_path / "nope.pdf"), "lab", None, None)
    assert out.status == "failed" and out.error_code == "FILE_INVALID" and out.rows == []
    assert str(tmp_path) not in " ".join(out.warnings)                # no path in anything shown (S10)


def test_ex06b_unreadable_file_yields_no_rows_and_review_all_not_a_crash(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"")
    out = extract_report(str(bad), "lab", None, None)
    assert out.status == "ok" and not out.rows and out.review_all and NO_ROWS_WARNING in out.warnings


def test_ex06c_unexpected_exception_is_generic(monkeypatch, tmp_path):
    def boom(path):
        raise RuntimeError("secret value 6.9 at /private/path")

    monkeypatch.setattr(pipeline, "_run_ocr_safe", boom)
    f = tmp_path / "a.csv"
    f.write_text("Test,Result\nHb,1\n")
    out = extract_report(str(f), "lab", None, None)
    assert out.status == "failed" and out.error_code == "EXTRACTION_ERROR"
    assert "secret" not in repr(out.warnings) and "/private" not in repr(out.warnings)


def test_ex07_demographics_sentence_is_a_note_not_a_warning(tmp_path):
    path = text_pdf(tmp_path / "n1.pdf", N1)
    none = extract_report(path, "lab", None, None)
    assert any("sex and age not provided" in n for n in none.notes) and not any("not provided" in w for w in none.warnings)
    full = extract_report(path, "lab", "male", 45)
    assert full.notes == []


def test_ex08_extraction_never_scores_anything(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("scoring component called during extraction")

    monkeypatch.setattr(pipeline, "predict_tabular", boom)
    monkeypatch.setattr(pipeline, "_explain_report_safe", boom)
    monkeypatch.setattr(pipeline, "_run_ner_safe", boom)
    monkeypatch.setattr(pipeline, "_rag_service", boom)
    monkeypatch.setattr(pipeline, "analyze_blood_report", boom)
    import app.services.ensemble_predictor as ens
    import app.services.ingest_urinalysis_kb as kb
    monkeypatch.setattr(ens, "ensemble_predict", boom)
    monkeypatch.setattr(kb, "query_urinalysis_kb", boom)
    monkeypatch.setattr(clinical_ner_service, "_apply_urine_pattern_rules", boom)
    lines = N1 + URINE_ONLY
    out = extract_report(text_pdf(tmp_path / "x.pdf", lines), "lab", "male", 45)
    assert out.status == "ok" and out.rows


def test_n1_review_rows_match_the_clinical_expectation(tmp_path):
    """Report N1: platelets 12000/cumm is critical (NR-CRITICAL); TLC has no unit (NR-UNIT); the rest is clean."""
    out = extract_report(text_pdf(tmp_path / "n1.pdf", N1), "lab", "male", 45)
    by = {r.name_raw: r for r in out.rows}
    assert by["Platelet Count"].review_codes[0] == "NR-CRITICAL"
    assert "NR-UNIT" in by["Total Leucocyte Count"].review_codes
    clean = [n for n, r in by.items() if not r.needs_review]
    assert set(clean) == {"Haemoglobin", "Serum Sodium", "Serum Potassium", "Serum Creatinine", "Glucose Fasting"}
    assert {r.specimen for r in out.rows} == {"serum"}


def test_rr16_unread_numeric_line_becomes_an_unread_row(tmp_path):
    lines = ["Haemoglobin 14.2 g/dL 13.0 - 17.0", "Unknown thing 5 x"]
    assert parse_lab_text_traced("\n".join(lines)).unread[0].text == "Unknown thing 5 x"      # precondition
    out = extract_report(text_pdf(tmp_path / "r.pdf", lines), "lab", "male", 45)
    unread = [r for r in out.rows if r.kind == "unread_line"]
    assert len(unread) == 1 and unread[0].review_codes == ["NR-UNREAD"] and unread[0].source_text == "Unknown thing 5 x"
    assert unread[0].needs_review and unread[0].parsed_payload is None and unread[0].source_page == 1


def test_csv_rows_carry_the_file_line_and_full_confidence(tmp_path):
    f = tmp_path / "r.csv"
    f.write_text("Report: fictional\n\nTest,Result,Unit,Reference\nHaemoglobin,14.2,g/dL,13.0-17.0\n\n"
                 "Serum Potassium,4.2,mmol/L,3.5-5.1\n")
    out = extract_report(str(f), "lab", "male", 45)
    assert out.file_kind == "csv" and out.pages == []
    by = {r.name_raw: r for r in out.rows}
    assert by["Haemoglobin"].source_text == "Haemoglobin,14.2,g/dL,13.0-17.0"
    assert by["Serum Potassium"].source_text == "Serum Potassium,4.2,mmol/L,3.5-5.1"
    for r in out.rows:
        assert r.source_page is None and r.source_bbox is None and r.confidence == 1.0 and r.origin == "csv"
        assert r.review_codes == [] and not r.needs_review


def test_m2_plain_text_csv_rows_keep_their_own_line(tmp_path):
    """T20 M2 (S9). A ``.csv`` without a delimiter is read as plain text, whose line ids count the text's own lines
    from 0; they used to be read as 1-based file lines, so every row showed the line above it (K 6.9 showed the
    haemoglobin line). On a CSV job the source text is all the clinician has to check a value against."""
    f = tmp_path / "plain.csv"
    f.write_text("Laboratory Report 2026\n\n  Haemoglobin 14.2 g/dL 13.0 - 17.0\nSerum Potassium 6.9 mmol/L 3.5 - 5.1\n")
    out = extract_report(str(f), "lab", "male", 45)
    rows = [(r.name_raw, r.value_num, r.source_text) for r in out.rows if r.kind == "row"]
    assert rows == [("Haemoglobin", 14.2, "Haemoglobin 14.2 g/dL 13.0 - 17.0"),
                    ("Serum Potassium", 6.9, "Serum Potassium 6.9 mmol/L 3.5 - 5.1")]
    assert all(r.origin == "csv" and r.source_page is None for r in out.rows)


def test_l2_unlocated_row_on_an_ocr_page_is_ocr(tmp_path, monkeypatch):
    """T20 L2 (FR-7.1). A row read by OCR whose line got no box is still an OCR row: its reading confidence is not
    known, so it must not show the 1.0 of native text; it needs review because it could not be located."""
    from app.services.review.layout import DocumentLayout, PageLayout

    text = "Serum Potassium 4.2 mmol/L 3.5 - 5.1"
    page = PageLayout(n=1, width=595.0, height=842.0, unit="pt", method="ocr", lines=[])
    layout = DocumentLayout.build("pdf", text, [text], [page])
    assert layout.physical[0].page == 1 and layout.physical[0].line is None          # precondition: no box
    ocr = type("Ocr", (), {"raw_text": text, "confidence": 0.9, "pages": [text], "layout": layout})()
    monkeypatch.setattr(pipeline, "_run_ocr_safe", lambda path: ocr)
    out = extract_report(text_pdf(tmp_path / "s.pdf", [text]), "lab", "male", 45)
    (row,) = [r for r in out.rows if r.kind == "row"]
    assert row.origin == "ocr" and row.confidence < 1.0 and row.source_bbox is None
    assert "NR-NOLOCATE" in row.review_codes and row.needs_review


# ── P3 T06: the column reader is a cross-check, never the reader (plans/P3.md 4.3, EX-P3-01..05) ──────────────

def _table_pdf(tmp_path, rows, name="t.pdf"):
    from tests.p3_helpers import grid, write_pdf

    hdr = ["Test Name", "Result", "Units", "Reference Range"]
    return write_pdf(tmp_path / name, [grid([40, 305, 375, 445], [hdr, *rows], y0=100)])


GOOD_ROWS = [["Hemoglobin", "14.2", "g/dL", "13.0-17.0"], ["Sodium", "139", "mmol/L", "135-145"],
             ["Potassium", "4.2", "mmol/L", "3.5-5.1"]]


def test_ex_p3_01_when_both_readings_agree_no_row_is_flagged_for_its_columns(tmp_path):
    out = extract_report(_table_pdf(tmp_path, GOOD_ROWS), "lab", "male", 45)
    rows = [r for r in out.rows if r.kind == "row"]
    assert [r.name_raw for r in rows] == ["Hemoglobin", "Sodium", "Potassium"]
    assert all(r.origin == "text" and "NR-COLUMN" not in r.review_codes for r in rows)


def test_ex_p3_02_a_disagreeing_column_reading_flags_that_row_only_and_the_text_values_stay(tmp_path, monkeypatch):
    from app.services import lab_report_column_parser as cp

    real = cp.read_cells

    def other_sodium(cells):
        got = real(cells)
        if got is not None and got.name == "Sodium":
            got.value_text = "193"                       # the columns say 193 where the text path read 139
        return got

    monkeypatch.setattr(cp, "read_cells", other_sodium)
    out = extract_report(_table_pdf(tmp_path, GOOD_ROWS), "lab", "male", 45)
    by_name = {r.name_raw: r for r in out.rows if r.kind == "row"}
    assert "NR-COLUMN" in by_name["Sodium"].review_codes and by_name["Sodium"].value_num == 139
    assert by_name["Sodium"].origin == "text"             # the column reader never replaces the text reading
    assert "NR-COLUMN" not in by_name["Hemoglobin"].review_codes and "NR-COLUMN" not in by_name["Potassium"].review_codes


def test_ex_p3_03_a_column_row_replaces_an_unread_line_and_only_that(tmp_path):
    rows = [*GOOD_ROWS, ["Zorbit Marker", "7", "", ""]]       # unknown test, no unit, no range: the text reader drops it
    out = extract_report(_table_pdf(tmp_path, rows), "lab", "male", 45)
    unread = [r for r in out.rows if r.kind == "unread_line"]
    (zor,) = [r for r in out.rows if r.kind == "row" and "zorbit" in r.name_raw.lower()]
    assert not unread and out.unread_count == 0
    assert zor.origin == "column" and zor.value_num == 7 and "NR-COLUMN" in zor.review_codes
    assert "NR-UNKNOWN-TEST" in zor.review_codes and zor.source_bbox is not None
    assert all(r.origin == "text" for r in out.rows if r.kind == "row" and r is not zor)


def test_ex_p3_04_a_column_reading_with_no_result_is_never_a_row(tmp_path):
    from app.services.lab_report_column_parser import read_cells

    assert read_cells({"name": "Hemoglobin: 9.2 g/dL (Ref", "value": "LOW", "unit": "", "range": ""}) is None
    assert read_cells({"name": "Hemoglobin", "value": "", "unit": "g/dL", "range": "13.0-17.0"}) is None
    got = read_cells({"name": "Hemoglobin", "value": "9.2", "unit": "g/dL", "range": "13.0-17.0"})
    assert (got.name, got.value_text, got.unit, got.ref_raw) == ("Hemoglobin", "9.2", "g/dL", "13.0-17.0")


def test_ex_p3_05_the_wholesale_column_path_is_gone():
    assert not hasattr(pipeline, "_column_parser_output_usable")
    assert not hasattr(pipeline, "_parse_column_lab_report_safe")
